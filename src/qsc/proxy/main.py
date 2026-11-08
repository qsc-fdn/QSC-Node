# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import argparse
import os

from waitress import serve

from qsc.core import config
from qsc.core.config import ConfigError
from qsc.core.misc import logger
from qsc.proxy.app import create_app
from qsc.proxy.clients import GrpcClients
from qsc.proxy.payments import PaymentService, read_slaves


def parse_arguments():
    parser = argparse.ArgumentParser(description='QSC gRPC/JSON proxy')
    parser.add_argument('--qrldir', '-d', dest='qsc_dir', default=None,
                        help="Use a different directory for node data/configuration")
    parser.add_argument('--network-type', dest='network_type', choices=['mainnet', 'testnet'],
                        default='mainnet', required=False)
    return parser.parse_args()


def main():
    args = parse_arguments()
    qsc_dir_post_fix = ''
    copy_files = []
    if args.qsc_dir is None:
        args.qsc_dir = config.user.qsc_dir
        if args.network_type == 'testnet':
            qsc_dir_post_fix = '-testnet'
    if args.network_type == 'testnet':
        package_directory = os.path.dirname(os.path.abspath(__file__))
        copy_files.append(os.path.join(package_directory, '../network/testnet/genesis.yml'))
        copy_files.append(os.path.join(package_directory, '../network/testnet/config.yml'))

    config.user.qsc_dir = os.path.expanduser(os.path.normpath(args.qsc_dir) + qsc_dir_post_fix)
    config.create_path(config.user.qsc_dir, copy_files)
    try:
        config.user.load_yaml(config.user.config_path)
    except ConfigError as exc:
        logger.error('Invalid configuration: %s', exc)
        return False

    clients = GrpcClients.from_config()
    payments = PaymentService(clients.public_stub,
                              read_slaves(config.user.mining_pool_payment_wallet_path))
    app = create_app(clients, payments)
    serve(app, host=config.user.grpc_proxy_host, port=config.user.grpc_proxy_port,
          threads=config.user.grpc_proxy_threads)
