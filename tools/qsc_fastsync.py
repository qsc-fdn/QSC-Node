# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
Secure checkpoint-snapshot bootstrap.

Trust model: a threshold-signed network manifest supplies a checkpoint header
hash. For PoW chains the checkpoint must also carry the difficulty metadata
needed to validate block H+1; PoS derives difficulty from a fixed constant, so
its checkpoints only need ``{height, hash}``. The snapshot's state root must
equal the checkpoint header's state root. The provider is untrusted for the
state and headers; blocks after H are validated normally.

    PYTHONPATH=src python tools/qsc_fastsync.py --qscdir /tmp/qsc-fast \\
        --server 127.0.0.1:19009 --manifest network.json \\
        --manifest-keyring keys.json --manifest-threshold 2 \\
        --checkpoint-height 100000 --network-id qsc-mainnet

Snapshots are currently served for a node's tip only, so the provider must be
at the checkpoint height (or serve an archived checkpoint snapshot).
"""
import argparse
import json
import os
import sys

import grpc
from qsc.core.misc.grpc_config import channel as grpc_channel

from qsc import network_manifest as nm
from qsc.core import config
from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from qsc.core.checkpoints import parse_checkpoint_records
from qsc.core.state_snapshot import fetch_snapshot
from qsc.generated import qsc_pb2, qsc_pb2_grpc


def _checkpoint_records(args):
    with open(args.manifest) as f:
        manifest = json.load(f)
    with open(args.manifest_keyring) as f:
        keyring = json.load(f)
    genesis = GenesisBlock()
    nm.verify_manifest(manifest, keyring, args.manifest_threshold,
                       expected_network_id=args.network_id,
                       expected_immutable={'genesis_header_hash': genesis.headerhash.hex(),
                                           'address_format': 'qrl2-64'})
    checkpoints = manifest.get('payload', {}).get('operational', {}).get('checkpoints', [])
    return parse_checkpoint_records(checkpoints)


def _fetch(args):
    records = _checkpoint_records(args)
    record = records.get(args.checkpoint_height)
    if record is None:
        raise SystemExit('checkpoint height not present in the manifest')

    channel = grpc_channel(args.server)
    stub = qsc_pb2_grpc.PublicAPIStub(channel)
    response = stub.GetBlockByNumber(
        qsc_pb2.GetBlockByNumberReq(block_number=args.checkpoint_height))
    from qsc.core.checkpoints import validate_block_body, validate_block_header

    block = Block(response.block)
    validate_block_header(block, expected_hash=record['hash'],
                          expected_height=args.checkpoint_height)
    validate_block_body(block)
    expected_supply = record.get('total_coin_supply')
    if expected_supply is None:
        raise SystemExit('checkpoint has no total_coin_supply in the signed manifest')
    snapshot = fetch_snapshot(
        lambda request: stub.GetStateSnapshot(request),
        header_hash=block.headerhash,
        expected_block_number=args.checkpoint_height,
        expected_state_root=bytes(block.blockheader.state_root),
        expected_total_coin_supply=expected_supply)
    prior = []
    start = max(0, args.checkpoint_height - args.prior_count)
    for number in range(start, args.checkpoint_height):
        response = stub.GetBlockByNumber(qsc_pb2.GetBlockByNumberReq(block_number=number))
        prior.append(Block(response.block))
    return block, snapshot, record, prior


def _local(args):
    records = _checkpoint_records(args)
    record = records.get(args.checkpoint_height)
    if record is None:
        raise SystemExit('checkpoint height not present in the manifest')
    with open(args.block_json) as f:
        block = Block.from_json(json.dumps(json.load(f)))
    with open(args.snapshot) as f:
        snapshot = json.load(f)
    prior = []
    if args.prior_blocks_json:
        with open(args.prior_blocks_json) as f:
            prior = [Block.from_json(json.dumps(item)) for item in json.load(f)]
    return block, snapshot, record, prior


def main(argv=None):
    parser = argparse.ArgumentParser(prog='qsc-fastsync')
    parser.add_argument('--qscdir', required=True)
    parser.add_argument('--manifest', required=True)
    parser.add_argument('--manifest-keyring', required=True)
    parser.add_argument('--manifest-threshold', type=int, default=2)
    parser.add_argument('--network-id', default='qsc-mainnet')
    parser.add_argument('--network-type', choices=('mainnet', 'testnet'), default='mainnet')
    parser.add_argument('--checkpoint-height', type=int, required=True)
    parser.add_argument('--prior-count', type=int, default=100)
    parser.add_argument('--server', default=None)
    parser.add_argument('--block-json', default=None)
    parser.add_argument('--snapshot', default=None)
    parser.add_argument('--prior-blocks-json', default=None)
    args = parser.parse_args(argv)
    config.user.qsc_dir = os.path.expanduser(args.qscdir)
    config.create_path(config.user.qsc_dir)
    config.user.network_type = args.network_type
    if args.network_type == 'testnet':
        config.user.genesis_prev_headerhash = b'Final Testnet'

    if args.server:
        block, snapshot, record, prior = _fetch(args)
    elif args.block_json and args.snapshot:
        block, snapshot, record, prior = _local(args)
    else:
        raise SystemExit('provide --server, or --block-json and --snapshot')

    state = State()
    chain_manager = ChainManager(state)
    chain_manager.bootstrap_from_checkpoint(block, snapshot, record, prior_blocks=prior)
    print('bootstrapped at block %d %s (state root %s)' %
          (block.block_number, block.headerhash.hex(), block.blockheader.state_root.hex()))


if __name__ == '__main__':
    sys.exit(main())
