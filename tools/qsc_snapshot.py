# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
State snapshot utility.

    PYTHONPATH=src python tools/qsc_snapshot.py export --qscdir ~/.qsc --out state.json
    PYTHONPATH=src python tools/qsc_snapshot.py verify --snapshot state.json
    PYTHONPATH=src python tools/qsc_snapshot.py import --qscdir /tmp/qsc-new --snapshot state.json
    PYTHONPATH=src python tools/qsc_snapshot.py download --server 127.0.0.1:19009 --out state.json
    PYTHONPATH=src python tools/qsc_snapshot.py prune --qscdir ~/.qsc --keep 1000
"""
import argparse
import os
import sys

import grpc
from qsc.core.misc.grpc_config import channel as grpc_channel

from qsc.core import config
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from qsc.core.state_snapshot import (export_snapshot, fetch_snapshot, import_snapshot,
                                     read_snapshot_file, verify_snapshot, write_snapshot_file)
from qsc.generated import qsc_pb2_grpc


def _open_chain(qsc_dir):
    config.user.qsc_dir = os.path.expanduser(qsc_dir)
    config.create_path(config.user.qsc_dir)
    state = State()
    chain_manager = ChainManager(state)
    if not chain_manager.load(GenesisBlock()):
        raise SystemExit('failed to load the chain state')
    return state, chain_manager


def _write(path, snapshot):
    write_snapshot_file(path, snapshot)


def cmd_export(args):
    state, chain_manager = _open_chain(args.qscdir)
    snapshot = export_snapshot(state, chain_manager.last_block)
    _write(args.out, snapshot)
    print('wrote %s (%d accounts, root %s)' %
          (args.out, len(snapshot['accounts']), snapshot['state_root']))


def cmd_verify(args):
    snapshot = read_snapshot_file(args.snapshot)
    root = verify_snapshot(snapshot)
    print('OK %d accounts, root %s' % (len(snapshot['accounts']), root.hex()))


def cmd_import(args):
    snapshot = read_snapshot_file(args.snapshot)
    config.user.qsc_dir = os.path.expanduser(args.qscdir)
    config.create_path(config.user.qsc_dir)
    state = State()
    root = import_snapshot(state, snapshot)
    print('imported %d accounts, root %s' % (len(snapshot['accounts']), root.hex()))


def cmd_download(args):
    channel = grpc_channel(args.server)
    stub = qsc_pb2_grpc.PublicAPIStub(channel)
    header_hash = bytes.fromhex(args.header_hash) if args.header_hash else None
    snapshot = fetch_snapshot(lambda request: stub.GetStateSnapshot(request),
                              header_hash=header_hash, page_size=args.page_size)
    _write(args.out, snapshot)
    print('wrote %s (%d accounts, root %s)' %
          (args.out, len(snapshot['accounts']), snapshot['state_root']))


def cmd_prune(args):
    _, chain_manager = _open_chain(args.qscdir)
    deleted = chain_manager.prune_state_history(args.keep)
    print('pruned %d state-tree entries' % deleted)


def cmd_prune_blocks(args):
    state, chain_manager = _open_chain(args.qscdir)
    blocks, txs = chain_manager.prune_block_bodies(args.keep)
    print('pruned %d block bodies and %d transaction metadata records' % (blocks, txs))


def cmd_compact(args):
    state, _ = _open_chain(args.qscdir)
    state.compact()
    print('compacted state database')


def main(argv=None):
    parser = argparse.ArgumentParser(prog='qsc-snapshot')
    sub = parser.add_subparsers(dest='command', required=True)

    export = sub.add_parser('export', help='export the local tip state')
    export.add_argument('--qscdir', required=True)
    export.add_argument('--out', required=True)
    export.set_defaults(func=cmd_export)

    verify = sub.add_parser('verify', help='verify a snapshot file')
    verify.add_argument('--snapshot', required=True)
    verify.set_defaults(func=cmd_verify)

    imp = sub.add_parser('import', help='import a snapshot into an empty state dir')
    imp.add_argument('--qscdir', required=True)
    imp.add_argument('--snapshot', required=True)
    imp.set_defaults(func=cmd_import)

    download = sub.add_parser('download', help='download and verify a snapshot over gRPC')
    download.add_argument('--server', required=True)
    download.add_argument('--out', required=True)
    download.add_argument('--header-hash', default=None)
    download.add_argument('--page-size', type=int, default=200)
    download.set_defaults(func=cmd_download)

    prune = sub.add_parser('prune', help='prune content-addressed state history')
    prune.add_argument('--qscdir', required=True)
    prune.add_argument('--keep', type=int, default=None)
    prune.set_defaults(func=cmd_prune)

    prune_blocks = sub.add_parser('prune-blocks', help='replace old block bodies with headers')
    prune_blocks.add_argument('--qscdir', required=True)
    prune_blocks.add_argument('--keep', type=int, default=1000)
    prune_blocks.set_defaults(func=cmd_prune_blocks)

    compact = sub.add_parser('compact', help='compact the LevelDB state database')
    compact.add_argument('--qscdir', required=True)
    compact.set_defaults(func=cmd_compact)

    args = parser.parse_args(argv)
    return args.func(args) or 0


if __name__ == '__main__':
    sys.exit(main())
