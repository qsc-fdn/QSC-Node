#!/usr/bin/env python3
"""Stake / unstake / withdraw for PoS validators using their ML-DSA keys.

The wallet CLI signs staking transactions with wallet keys, but validator
nodes use ML-DSA keys (pos-*.json). This tool signs those transactions with
the ML-DSA key directly so a validator can bond, unbond and withdraw stake.

Examples:
    PYTHONPATH=src python tools/pos_stake.py stake \
        --key ~/.qsc-longtest/pos-b.json --amount 10000 --rpc 127.0.0.1:20009
    PYTHONPATH=src python tools/pos_stake.py unstake \
        --key ~/.qsc-longtest/pos-b.json --amount 10000 --rpc 127.0.0.1:20009
    PYTHONPATH=src python tools/pos_stake.py withdraw \
        --key ~/.qsc-longtest/pos-b.json --amount 10000 --rpc 127.0.0.1:20009
"""
import argparse
import json
import os

import grpc

from qsc.core import config
from qsc.crypto import slhdsa
from qsc.core.txs.StakeTransaction import StakeTransaction
from qsc.core.txs.UnstakeTransaction import UnstakeTransaction
from qsc.core.txs.WithdrawStakeTransaction import WithdrawStakeTransaction
from qsc.generated import qsc_pb2, qsc_pb2_grpc

SHOR = 10 ** 9


def _load_key(path):
    with open(os.path.expanduser(path)) as f:
        data = json.load(f)
    return slhdsa.KeyPair.from_keys(bytes.fromhex(data['public_key']),
                                    bytes.fromhex(data['secret_key']),
                                    data['algorithm'])


def _stub(rpc):
    return qsc_pb2_grpc.PublicAPIStub(grpc.insecure_channel(rpc))


def _nonce(stub, key):
    resp = stub.GetAddressState(qsc_pb2.GetAddressStateReq(address=key.address), timeout=5)
    return resp.state.nonce


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['stake', 'unstake', 'withdraw'])
    parser.add_argument('--key', required=True, help='path to pos-*.json validator key')
    parser.add_argument('--amount', type=float, required=True, help='amount in QSC')
    parser.add_argument('--fee', type=float, default=0.0, help='fee in QSC')
    parser.add_argument('--rpc', default='127.0.0.1:20009', help='node public API host:port')
    parser.add_argument('--network', default='testnet', choices=['mainnet', 'testnet'],
                        help='chain id used for signing')
    args = parser.parse_args()

    config.user.network_type = args.network
    if args.network == 'testnet':
        config.user.genesis_prev_headerhash = b'Final Testnet'

    key = _load_key(args.key)
    stub = _stub(args.rpc)
    amount = int(args.amount * SHOR)
    fee = int(args.fee * SHOR)

    tx_classes = {'stake': StakeTransaction, 'unstake': UnstakeTransaction,
                  'withdraw': WithdrawStakeTransaction}
    tx = tx_classes[args.action].create(key.pk, amount, fee)
    tx._data.nonce = _nonce(stub, key) + 1
    next_height = int(stub.GetHeight(qsc_pb2.GetHeightReq(), timeout=5).height) + 1
    tx.sign(key, height=next_height)

    print('%s: amount=%d shor, fee=%d, nonce=%d, txhash=%s' %
          (args.action, amount, fee, tx._data.nonce, tx.txhash.hex()))

    resp = stub.PushTransaction(qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata),
                                timeout=10)
    code = qsc_pb2.PushTransactionResp.ResponseCode.Name(resp.error_code)
    print('push: %s (%s)' % (code, resp.error_description))


if __name__ == '__main__':
    main()
