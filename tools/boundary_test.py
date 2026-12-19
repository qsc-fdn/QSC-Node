# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Live boundary tests for QSC transactions and API paging.

The harness creates fresh funded ML-DSA accounts and checks:
  * exact amount + fee == balance
  * amount + fee exceeding balance by one shor
  * zero-fee transfer
  * duplicate-nonce double-spend attempt
  * state-snapshot paging with a small page size

Usage:
    PYTHONPATH=src python tools/boundary_test.py \
      --funding-key ~/.qsc/genesis_keys.json --follow-port 20109
"""
import argparse
import json
import os
import sys
import time

from qsc.core import config
from qsc.core.misc.grpc_config import channel
from qsc.core.misc.helper import parse_qaddress
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.crypto.slhdsa import KeyPair
from qsc.generated import qsc_pb2, qsc_pb2_grpc


class BoundaryFailure(Exception):
    pass


def _stub(port, host='127.0.0.1'):
    return qsc_pb2_grpc.PublicAPIStub(channel('%s:%d' % (host, port)))


def _state(stub, address):
    return stub.GetOptimizedAddressState(qsc_pb2.GetAddressStateReq(address=address), timeout=20).state


def _node(stub):
    return stub.GetNodeState(qsc_pb2.GetNodeStateReq(), timeout=20).info


def _wait(predicate, timeout, label):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(1)
    raise BoundaryFailure('timed out waiting for %s' % label)


def _key_from_record(record):
    """Accept the aggregate key file (pk/sk/scheme) or a split one-key file.

    ``genesis_keys.json`` no longer carries secrets, so a single key can be
    passed as the file that holds it: {algorithm, public_key, secret_key}.
    """
    pk = record.get('pk') or record.get('public_key')
    sk = record.get('sk') or record.get('secret_key')
    if not pk or not sk:
        raise BoundaryFailure(
            'key record carries no secret key: genesis_keys.json holds public material '
            'only, so pass a per-key file (e.g. ~/.qsc/genesis_keys.json.d/treasury.json)')
    scheme = record.get('scheme') or record.get('algorithm')
    return KeyPair.from_keys(bytes.fromhex(pk), bytes.fromhex(sk), scheme)


def _load_founder(path, index):
    data = json.load(open(os.path.expanduser(path)))
    record = data.get('founders', [data])[index]
    key = _key_from_record(record)
    address = parse_qaddress(record['qaddress']) if record.get('qaddress') else key.address
    return key, address


def _push(stub, key, nonce, recipient, amount, fee):
    tx = TransferTransaction.create(addrs_to=[recipient], amounts=[amount], message_data=None,
                                    fee=fee, public_key=key.pk)
    tx._data.nonce = nonce
    tx.sign(key)
    response = stub.PushTransaction(qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata), timeout=20)
    return tx, response


def _fund(stub, founder_key, founder_address, recipients, amount, fee, timeout):
    tx = TransferTransaction.create(addrs_to=recipients, amounts=[amount] * len(recipients),
                                    message_data=None, fee=fee, public_key=founder_key.pk)
    tx._data.nonce = _state(stub, founder_address).nonce + 1
    tx.sign(founder_key)
    response = stub.PushTransaction(qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata), timeout=20)
    if response.error_code != qsc_pb2.PushTransactionResp.SUBMITTED:
        raise BoundaryFailure('funding rejected: %s' % response.error_description)
    _wait(lambda: all(_state(stub, a).balance >= amount for a in recipients), timeout, 'funding confirmation')


def _wait_nonce(stub, address, nonce, timeout):
    return _wait(lambda: _state(stub, address).nonce >= nonce, timeout, 'nonce %d' % nonce)


def _snapshot_pages(stub, page_size):
    after = b''
    accounts = []
    roots = set()
    pages = 0
    while True:
        response = stub.GetStateSnapshot(
            qsc_pb2.GetStateSnapshotReq(after=after, limit=page_size), timeout=30)
        pages += 1
        roots.add(bytes(response.state_root))
        accounts.extend(bytes(item.address) for item in response.accounts)
        if response.done:
            break
        if not response.next_after:
            raise BoundaryFailure('snapshot page did not make progress')
        after = bytes(response.next_after)
    if len(set(accounts)) != len(accounts):
        raise BoundaryFailure('snapshot returned duplicate accounts')
    if len(roots) != 1:
        raise BoundaryFailure('snapshot pages returned different roots')
    return pages, len(accounts), bytes(next(iter(roots))).hex()


def run(args):
    from qsc.core import chainid
    stub = _stub(args.rpc_port, args.host)
    follower = _stub(args.follow_port, args.host) if args.follow_port else None
    chainid.set_height_getter(lambda: int(stub.GetHeight(qsc_pb2.GetHeightReq(), timeout=10).height))
    founder_key, founder_address = _load_founder(args.funding_key, args.funding_index)
    if args.key_file:
        records = json.load(open(os.path.expanduser(args.key_file)))
        records = records if isinstance(records, list) else [records]
        if len(records) < 4:
            raise BoundaryFailure('--key-file must contain at least four sender records')
        accounts = [_key_from_record(record) for record in records[:4]]
    else:
        accounts = [KeyPair.generate(args.scheme) for _ in range(4)]
    addresses = [key.address for key in accounts]
    recipient_a = KeyPair.generate(args.scheme).address
    recipient_b = KeyPair.generate(args.scheme).address
    recipient_c = KeyPair.generate(args.scheme).address
    recipient_d1 = KeyPair.generate(args.scheme).address
    recipient_d2 = KeyPair.generate(args.scheme).address
    results = []
    fee = args.fee

    if args.fund_amount > 0:
        _fund(stub, founder_key, founder_address, addresses, args.fund_amount, fee, args.timeout)
    before = _node(stub)
    bases = [_state(stub, address).nonce for address in addresses]
    print('accounts=%d height=%d nonces=%s' % (len(addresses), before.block_height, bases), flush=True)

    # 1. Exact amount + fee equals balance.
    exact_account = accounts[0]
    exact_balance = _state(stub, exact_account.address).balance
    exact_amount = exact_balance - fee
    exact_nonce = bases[0] + 1
    _, response = _push(stub, exact_account, exact_nonce, recipient_a, exact_amount, fee)
    if response.error_code != qsc_pb2.PushTransactionResp.SUBMITTED:
        raise BoundaryFailure('exact-balance transfer rejected at push: %s' % response.error_description)
    _wait_nonce(stub, exact_account.address, exact_nonce, args.timeout)
    exact_state = _state(stub, exact_account.address)
    if exact_state.balance != 0:
        raise BoundaryFailure('exact-balance transfer left %d shor' % exact_state.balance)
    results.append({'test': 'exact_balance', 'status': 'pass', 'balance': 0})
    print('PASS exact_balance', flush=True)

    # 2. One shor over the available balance must not be mined.
    over_account = accounts[1]
    over_balance = _state(stub, over_account.address).balance
    over_nonce = bases[1] + 1
    over_tx, response = _push(stub, over_account, over_nonce, recipient_b, over_balance - fee + 1, fee)
    if response.error_code != qsc_pb2.PushTransactionResp.SUBMITTED:
        raise BoundaryFailure('over-balance transfer rejected at push unexpectedly')
    time.sleep(args.settle_seconds)
    if _state(stub, over_account.address).nonce != bases[1]:
        raise BoundaryFailure('over-balance transfer was mined')
    results.append({'test': 'over_balance_by_one', 'status': 'pass', 'nonce': bases[1]})
    print('PASS over_balance_by_one', flush=True)

    # 3. Zero-fee transfer is valid at the current base fee.
    zero_account = accounts[2]
    zero_nonce = bases[2] + 1
    zero_amount = max(1, _state(stub, zero_account.address).balance // 2)
    _, response = _push(stub, zero_account, zero_nonce, recipient_c, zero_amount, 0)
    if response.error_code != qsc_pb2.PushTransactionResp.SUBMITTED:
        raise BoundaryFailure('zero-fee transfer rejected: %s' % response.error_description)
    _wait_nonce(stub, zero_account.address, zero_nonce, args.timeout)
    results.append({'test': 'zero_fee', 'status': 'pass'})
    print('PASS zero_fee', flush=True)

    # 4. Two different transfers sharing the same nonce cannot both apply.
    duplicate_account = accounts[3]
    duplicate_nonce = bases[3] + 1
    duplicate_amount = max(1, _state(stub, duplicate_account.address).balance // 2)
    tx1, r1 = _push(stub, duplicate_account, duplicate_nonce, recipient_d1, duplicate_amount, fee)
    tx2, r2 = _push(stub, duplicate_account, duplicate_nonce, recipient_d2, duplicate_amount, fee)
    _wait_nonce(stub, duplicate_account.address, duplicate_nonce, args.timeout)
    d_state = _state(stub, duplicate_account.address)
    d1 = _state(stub, recipient_d1).balance
    d2 = _state(stub, recipient_d2).balance
    if d_state.nonce != duplicate_nonce:
        raise BoundaryFailure('duplicate-nonce account nonce is %d, expected %d' % (d_state.nonce, duplicate_nonce))
    if (d1 > 0) == (d2 > 0):
        raise BoundaryFailure('duplicate-nonce transfers applied %d/%d times' % (d1, d2))
    results.append({'test': 'duplicate_nonce', 'status': 'pass',
                    'push_codes': [int(r1.error_code), int(r2.error_code)]})
    print('PASS duplicate_nonce', flush=True)

    # 5. Snapshot paging boundary: tiny pages, no duplicates, one root.
    pages, account_count, root = _snapshot_pages(stub, args.snapshot_page_size)
    results.append({'test': 'snapshot_paging', 'status': 'pass', 'pages': pages,
                    'accounts': account_count, 'root': root})

    after = _node(stub)
    if follower:
        _wait(lambda: _node(follower).block_height >= after.block_height and
              bytes(_node(follower).block_last_hash) == bytes(after.block_last_hash),
              args.timeout, 'follower convergence')
        follow = _node(follower)
        results.append({'test': 'follower_convergence', 'status': 'pass',
                        'height': follow.block_height})

    print(json.dumps(results, indent=2), flush=True)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--rpc-port', type=int, default=20009)
    parser.add_argument('--follow-port', type=int, default=0)
    parser.add_argument('--funding-key', required=True)
    parser.add_argument('--key-file', default=None,
                        help='optional JSON list of four funded sender keys; set --fund-amount 0')
    parser.add_argument('--funding-index', type=int, default=0)
    parser.add_argument('--scheme', default='ml_dsa_44')
    parser.add_argument('--network-type', choices=('mainnet', 'testnet'), default='testnet')
    parser.add_argument('--fund-amount', type=int, default=3_000_000_000)
    parser.add_argument('--fee', type=int, default=1_000_000)
    parser.add_argument('--settle-seconds', type=int, default=35)
    parser.add_argument('--snapshot-page-size', type=int, default=2)
    parser.add_argument('--timeout', type=int, default=600)
    args = parser.parse_args(argv)
    config.user.network_type = args.network_type
    config.user.genesis_prev_headerhash = (b'Final Testnet' if args.network_type == 'testnet'
                                           else b'in the middle of every difficulty lies opportunity')
    try:
        return run(args)
    except (BoundaryFailure, OSError, ValueError, TimeoutError) as exc:
        print('boundary test failed: %s' % exc, file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
