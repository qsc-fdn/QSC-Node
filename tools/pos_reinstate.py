#!/usr/bin/env python3
"""Reinstate a slashed validator key and bond it again.

The key signs a ReinstateValidatorTransaction, then (unless --no-stake) a
StakeTransaction for the bond. Both are pushed to the node public API.
The key must be the validator's own ML-DSA/SLH-DSA key file (pos-*.json).

Example:
    PYTHONPATH=src python tools/pos_reinstate.py \
        --key ../QSC_deploy/deploy/keys/fleet-keys/e/pos-e.json \
        --rpc 127.0.0.1:19009 --network mainnet
"""
import argparse
import json
import os
import time

import grpc

from qsc.core import config, pos
from qsc.core.txs.ReinstateValidatorTransaction import ReinstateValidatorTransaction
from qsc.core.txs.StakeTransaction import StakeTransaction
from qsc.crypto import slhdsa
from qsc.generated import qsc_pb2, qsc_pb2_grpc

SHOR = 10 ** 9


def _load_key(path):
    with open(os.path.expanduser(path)) as f:
        data = json.load(f)
    return slhdsa.KeyPair.from_keys(bytes.fromhex(data['public_key']),
                                    bytes.fromhex(data['secret_key']),
                                    data['algorithm'])


def _nonce(stub, key):
    resp = stub.GetAddressState(qsc_pb2.GetAddressStateReq(address=key.address),
                                timeout=5)
    return int(resp.state.nonce)


def _height(stub):
    resp = stub.GetNodeState(qsc_pb2.GetNodeStateReq(), timeout=5)
    return int(resp.info.block_height)


def _signing_height(stub):
    return _height(stub) + 1


def _push(stub, tx, label):
    resp = stub.PushTransaction(qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata),
                                timeout=10)
    code = qsc_pb2.PushTransactionResp.ResponseCode.Name(resp.error_code)
    print('%s: push=%s (%s) nonce=%d txhash=%s' %
          (label, code, resp.error_description, tx._data.nonce, tx.txhash.hex()))
    return resp.error_code == qsc_pb2.PushTransactionResp.SUBMITTED


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--key', required=True, help='path to pos-*.json validator key')
    parser.add_argument('--rpc', default='127.0.0.1:19009', help='node public API host:port')
    parser.add_argument('--network', default='mainnet', choices=['mainnet', 'testnet'])
    parser.add_argument('--prior-slashed-height', type=int, required=True,
                        help='registry slashed_height value (0 for pre-activation slashes)')
    parser.add_argument('--amount', type=float, default=1000.0,
                        help='bond to stake again, in QSC')
    parser.add_argument('--no-stake', action='store_true', help='only send reinstate')
    parser.add_argument('--wait-activation', action='store_true',
                        help='wait until the chain reaches the reinstatement activation height')
    args = parser.parse_args()

    if args.network == 'testnet':
        config.user.genesis_prev_headerhash = b'Final Testnet'

    key = _load_key(args.key)
    stub = qsc_pb2_grpc.PublicAPIStub(grpc.insecure_channel(args.rpc))
    if args.wait_activation:
        while True:
            height = _height(stub)
            if height >= int(pos.REINSTATEMENT_ACTIVATION_HEIGHT):
                break
            print('waiting for activation: height %d, need %d' %
                  (height, pos.REINSTATEMENT_ACTIVATION_HEIGHT), flush=True)
            time.sleep(30)

    reinstate = ReinstateValidatorTransaction.create(
        key.pk, prior_slashed_height=args.prior_slashed_height, fee=0)
    reinstate._data.nonce = _nonce(stub, key) + 1
    reinstate.sign(key, height=_signing_height(stub))
    if not _push(stub, reinstate, 'reinstate'):
        raise SystemExit(1)

    if args.no_stake:
        return
    # Wait until the reinstate transaction is applied so the stake transaction
    # uses the next account nonce and is included after it.
    deadline = time.time() + 300
    while time.time() < deadline:
        if _nonce(stub, key) >= int(reinstate._data.nonce):
            break
        time.sleep(5)
    else:
        raise SystemExit('reinstate transaction was not included in time')
    stake = StakeTransaction.create(key.pk, int(args.amount * SHOR), 0)
    stake._data.nonce = int(reinstate._data.nonce) + 1
    stake.sign(key, height=_signing_height(stub))
    if not _push(stub, stake, 'stake'):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
