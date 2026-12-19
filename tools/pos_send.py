#!/usr/bin/env python3
"""Send QSC from a stateless (ML-DSA/SLH-DSA) key to one or more addresses.

The stock `qsc tx_transfer` signs with wallet keys. Treasury and validator
keys are ML-DSA, so this tool signs a TransferTransaction directly with an
ML-DSA key, matching the genesis-transfer signing path.

Example:
    PYTHONPATH=src python tools/pos_send.py \
        --key ~/.qsc-mainnet-validators/treasury.key.json \
        --to <addrhex> --amount 10000 --rpc 127.0.0.1:19009 --network mainnet
"""
import argparse
import json
import os

import grpc

from qsc.core import config
from qsc.crypto import slhdsa
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.generated import qsc_pb2, qsc_pb2_grpc

SHOR = 10 ** 9


def _load_key(path):
    with open(os.path.expanduser(path)) as f:
        data = json.load(f)
    return slhdsa.KeyPair.from_keys(bytes.fromhex(data['public_key']),
                                    bytes.fromhex(data['secret_key']),
                                    data['algorithm'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--key', required=True, help='path to an ML-DSA key JSON')
    parser.add_argument('--to', action='append', required=True,
                        help='destination address hex (repeatable)')
    parser.add_argument('--amount', type=float, required=True,
                        help='amount in QSC sent to EACH destination')
    parser.add_argument('--fee', type=float, default=0.0, help='fee in QSC')
    parser.add_argument('--rpc', default='127.0.0.1:19009',
                        help='node public API host:port')
    parser.add_argument('--network', default='mainnet', choices=['mainnet', 'testnet'],
                        help='chain id used for signing')
    args = parser.parse_args()

    config.user.network_type = args.network
    if args.network == 'testnet':
        config.user.genesis_prev_headerhash = b'Final Testnet'

    key = _load_key(args.key)
    stub = qsc_pb2_grpc.PublicAPIStub(grpc.insecure_channel(args.rpc))
    amount = int(args.amount * SHOR)
    fee = int(args.fee * SHOR)
    addrs = [bytes.fromhex(a) for a in args.to]

    tx = TransferTransaction.create(addrs_to=addrs, amounts=[amount] * len(addrs),
                                    message_data=None, fee=fee, public_key=key.pk)
    nonce = stub.GetAddressState(qsc_pb2.GetAddressStateReq(address=key.address),
                                 timeout=5).state.nonce
    tx._data.nonce = nonce + 1
    next_height = int(stub.GetHeight(qsc_pb2.GetHeightReq(), timeout=5).height) + 1
    tx.sign(key, height=next_height)

    print('send: amount=%d shor x %d, fee=%d, nonce=%d, txhash=%s' %
          (amount, len(addrs), fee, tx._data.nonce, tx.txhash.hex()))
    resp = stub.PushTransaction(qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata),
                                timeout=10)
    print('push: %s (%s)' % (qsc_pb2.PushTransactionResp.ResponseCode.Name(resp.error_code),
                             resp.error_description))


if __name__ == '__main__':
    main()
