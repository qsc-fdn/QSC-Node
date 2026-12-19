# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Live QSC stress harness.

Examples:
    PYTHONPATH=src python tools/stress_test.py --count 500 --senders 8 \
        --funding-key ~/.qsc/genesis_keys.json

    PYTHONPATH=src python tools/stress_test.py --count 1000 --senders 1 \
        --key-file /tmp/qsc-sender.json --fund-amount 0 --follow-port 20109

The harness funds ephemeral ML-DSA senders from a founder key, submits a burst
or multiple waves, then verifies nonce progress, mempool drain, follower
convergence, and state-size growth. It does not modify the chain directly.
"""
import argparse
import concurrent.futures
import json
import os
import statistics
import sys
import time

import grpc

from qsc.core.misc.helper import parse_qaddress
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.crypto.slhdsa import KeyPair
from qsc.generated import qsc_pb2, qsc_pb2_grpc
from qsc.core import config
from qsc.core.misc.grpc_config import channel


def _load_record(record):
    """Accept the aggregate key file (pk/sk/scheme) or a split one-key file."""
    pk = record.get('pk') or record.get('public_key')
    sk = record.get('sk') or record.get('secret_key')
    if not pk or not sk:
        raise SystemExit(
            'key record carries no secret key: genesis_keys.json holds public material '
            'only, so pass a per-key file (e.g. ~/.qsc/genesis_keys.json.d/treasury.json)')
    scheme = record.get('scheme') or record.get('algorithm')
    return KeyPair.from_keys(bytes.fromhex(pk), bytes.fromhex(sk), scheme)


def _load_json(path):
    with open(os.path.expanduser(path)) as f:
        return json.load(f)


def _stub(port, host='127.0.0.1'):
    return qsc_pb2_grpc.PublicAPIStub(channel('%s:%d' % (host, port)))


def _state(stub, address):
    return stub.GetOptimizedAddressState(qsc_pb2.GetAddressStateReq(address=address), timeout=15).state


def _node(stub):
    return stub.GetNodeState(qsc_pb2.GetNodeStateReq(), timeout=15).info


def _chain_stats(stub):
    return stub.GetChainStats(qsc_pb2.GetChainStatsReq(), timeout=15)


def _unconfirmed(stub, limit=10000):
    return len(stub.GetLatestData(
        qsc_pb2.GetLatestDataReq(filter=qsc_pb2.GetLatestDataReq.TRANSACTIONS_UNCONFIRMED,
                                 offset=0, quantity=limit), timeout=15).transactions)


def _wait_until(predicate, timeout, interval=1.0, label='condition'):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise TimeoutError('timed out waiting for %s' % label)


def _fund(stub, founder_key, founder_address, sender_addresses, amount, fee):
    needed = [a for a in sender_addresses if _state(stub, a).balance < amount]
    if not needed:
        return 0
    base = _state(stub, founder_address).nonce
    tx = TransferTransaction.create(addrs_to=needed, amounts=[amount] * len(needed),
                                    message_data=None, fee=fee, public_key=founder_key.pk)
    tx._data.nonce = base + 1
    tx.sign(founder_key)
    response = stub.PushTransaction(qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata), timeout=20)
    if response.error_code != qsc_pb2.PushTransactionResp.SUBMITTED:
        raise RuntimeError('funding failed: %s' % response.error_description)
    try:
        _wait_until(lambda: all(_state(stub, a).balance >= amount for a in needed),
                    max(300, len(needed) * 10), label='sender funding')
    except TimeoutError:
        raise RuntimeError('funding transaction %s was not confirmed' % bytes(response.tx_hash).hex())
    return 1


def _send_account(stub, key, start_nonce, count, recipient, amount, fee, check_size=True):
    accepted = 0
    failures = []
    latencies = []
    for index in range(count):
        tx = TransferTransaction.create(addrs_to=[recipient], amounts=[amount], message_data=None,
                                        fee=fee, public_key=key.pk)
        tx._data.nonce = start_nonce + index + 1
        tx.sign(key)
        started = time.perf_counter()
        try:
            response = stub.PushTransaction(qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata), timeout=20)
        except grpc.RpcError as exc:
            failures.append((index, 'rpc', str(exc)))
            continue
        latencies.append(time.perf_counter() - started)
        if response.error_code == qsc_pb2.PushTransactionResp.SUBMITTED:
            accepted += 1
        else:
            failures.append((index, response.error_code, response.error_description))
    return accepted, failures, latencies


def run(args):
    from qsc.core import chainid
    primary = _stub(args.rpc_port, args.host)
    follower = _stub(args.follow_port, args.host) if args.follow_port else None
    chainid.set_height_getter(lambda: int(primary.GetHeight(qsc_pb2.GetHeightReq(), timeout=10).height))
    before_stats = _chain_stats(primary)
    before_node = _node(primary)
    before_follow = _node(follower) if follower else None

    if args.key_file:
        key_records = _load_json(args.key_file)
        records = key_records if isinstance(key_records, list) else [key_records]
        sender_keys = [_load_record(record) for record in records]
    else:
        sender_keys = [KeyPair.generate(args.scheme) for _ in range(args.senders)]
    if not sender_keys:
        raise SystemExit('no senders configured')
    if args.keys_out and not args.key_file:
        records = [{'scheme': key.hash_function, 'qaddress': key.qaddress,
                    'pk': key.pk.hex(), 'sk': key.sk.hex()} for key in sender_keys]
        with open(os.path.expanduser(args.keys_out), 'w') as f:
            json.dump(records, f, indent=2)
        os.chmod(os.path.expanduser(args.keys_out), 0o600)

    sender_addresses = [key.address for key in sender_keys]
    print('sender_addresses=' + ','.join('q' + address.hex() for address in sender_addresses), flush=True)
    recipient = KeyPair.generate(args.scheme).address
    print('senders=%d recipient=q%s count=%d rpc=%d' %
          (len(sender_keys), recipient.hex(), args.count, args.rpc_port), flush=True)

    funding = 0
    if args.fund_amount > 0:
        if not args.funding_key:
            raise SystemExit('--funding-key is required when funding senders')
        funding_data = _load_json(args.funding_key)
        founder = funding_data.get('founders', [funding_data])[args.funding_index]
        founder_key = _load_record(founder)
        founder_address = (parse_qaddress(founder['qaddress'])
                           if founder.get('qaddress') else founder_key.address)
        funding = _fund(primary, founder_key, founder_address, sender_addresses,
                        args.fund_amount, args.fee)
        print('funding_transactions=%d' % funding, flush=True)

    starting_nonces = {key.address: _state(primary, key.address).nonce for key in sender_keys}
    remaining = args.count
    assignments = []
    for index, key in enumerate(sender_keys):
        count = remaining // (len(sender_keys) - index)
        assignments.append((key, starting_nonces[key.address], count))
        remaining -= count

    started = time.perf_counter()
    accepted = 0
    failures = []
    latencies = []

    def submit(assignment):
        key, nonce, count = assignment
        return _send_account(primary, key, nonce, count, recipient, args.amount, args.fee)

    if args.workers > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(args.workers, len(sender_keys))) as pool:
            for result in pool.map(submit, assignments):
                accepted += result[0]
                failures.extend(result[1])
                latencies.extend(result[2])
    else:
        for assignment in assignments:
            result = submit(assignment)
            accepted += result[0]
            failures.extend(result[1])
            latencies.extend(result[2])
    push_elapsed = time.perf_counter() - started
    print('submitted=%d accepted=%d failed=%d push_seconds=%.2f' %
          (accepted + len(failures), accepted, len(failures), push_elapsed), flush=True)

    expected_advance = accepted
    def nonce_progress():
        advance = 0
        for key in sender_keys:
            advance += _state(primary, key.address).nonce - starting_nonces[key.address]
        return advance

    try:
        _wait_until(lambda: nonce_progress() >= expected_advance,
                    args.timeout, label='transaction confirmation')
        _wait_until(lambda: _unconfirmed(primary) == 0,
                    args.timeout, label='mempool drain')
    except TimeoutError as exc:
        failures.append((-1, 'timeout', str(exc)))

    confirm_elapsed = time.perf_counter() - started
    after_stats = _chain_stats(primary)
    after_node = _node(primary)
    result = {
        'senders': len(sender_keys),
        'count': args.count,
        'funding_transactions': funding,
        'accepted': accepted,
        'failed': len(failures),
        'push_seconds': push_elapsed,
        'total_seconds': confirm_elapsed,
        'push_tps': accepted / push_elapsed if push_elapsed else 0,
        'confirmed_tps': accepted / confirm_elapsed if confirm_elapsed else 0,
        'p50_push_ms': statistics.median(latencies) * 1000 if latencies else 0,
        'p95_push_ms': sorted(latencies)[int(len(latencies) * 0.95)] * 1000 if latencies else 0,
        'height_before': before_node.block_height,
        'height_after': after_node.block_height,
        'state_mb_before': before_stats.state_size_mb,
        'state_mb_after': after_stats.state_size_mb,
        'unconfirmed_after': _unconfirmed(primary),
        'failures': failures[:20],
    }
    if follower:
        follow_started = time.perf_counter()
        try:
            _wait_until(lambda: _node(follower).block_height >= after_node.block_height and
                        bytes(_node(follower).block_last_hash) == bytes(after_node.block_last_hash),
                        args.timeout, label='follower convergence')
            follow = _node(follower)
            result['follower_height'] = follow.block_height
            result['follower_hash'] = bytes(follow.block_last_hash).hex()
            result['follower_converged'] = True
        except TimeoutError as exc:
            result['follower_converged'] = False
            result['failures'].append((-1, 'follower', str(exc)))
        result['follower_wait_seconds'] = time.perf_counter() - follow_started
        result['total_seconds'] = time.perf_counter() - started

    print(json.dumps(result, indent=2, sort_keys=True), flush=True)
    if args.json_out:
        with open(os.path.expanduser(args.json_out), 'w') as f:
            json.dump(result, f, indent=2, sort_keys=True)
    return 0 if accepted > 0 and result['failed'] == 0 else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--rpc-port', type=int, default=20009)
    parser.add_argument('--follow-port', type=int, default=0)
    parser.add_argument('--count', type=int, default=500)
    parser.add_argument('--senders', type=int, default=8)
    parser.add_argument('--workers', type=int, default=8)
    parser.add_argument('--scheme', default='ml_dsa_44')
    parser.add_argument('--network-type', choices=('mainnet', 'testnet'), default='testnet')
    parser.add_argument('--amount', type=int, default=1_000_000)
    parser.add_argument('--fee', type=int, default=1_000_000)
    parser.add_argument('--fund-amount', type=int, default=5_000_000_000)
    parser.add_argument('--funding-key', default=None)
    parser.add_argument('--funding-index', type=int, default=0)
    parser.add_argument('--key-file', default=None,
                        help='JSON key file, or JSON list of sender key records')
    parser.add_argument('--keys-out', default=None,
                        help='save generated sender key records to this JSON file (secret)')
    parser.add_argument('--timeout', type=int, default=600)
    parser.add_argument('--json-out', default=None)
    args = parser.parse_args(argv)
    config.user.network_type = args.network_type
    config.user.genesis_prev_headerhash = (b'Final Testnet' if args.network_type == 'testnet'
                                           else b'in the middle of every difficulty lies opportunity')
    try:
        return run(args)
    except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
        print('stress test failed: %s' % exc, file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
