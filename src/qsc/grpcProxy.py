# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Compatibility facade for the modular ``qsc.proxy`` package."""
from qsc.core import config
from qsc.proxy.app import create_app
from qsc.proxy.clients import GrpcClients
from qsc.proxy.main import main, parse_arguments
from qsc.proxy.payments import (PaymentService, read_slaves, set_unused_ots_key,
                                valid_payment_permission)


def get_public_stub():
    return GrpcClients.from_config().public_stub


def get_mining_stub():
    return GrpcClients.from_config().mining_stub


def get_unused_payment_xmss(public_stub):
    service = PaymentService(
        public_stub, read_slaves(config.user.mining_pool_payment_wallet_path))
    return service.get_unused_xmss()


__all__ = [
    'create_app',
    'get_mining_stub',
    'get_public_stub',
    'get_unused_payment_xmss',
    'main',
    'parse_arguments',
    'read_slaves',
    'set_unused_ots_key',
    'valid_payment_permission',
]

if __name__ == '__main__':
    main()
