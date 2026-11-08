# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from concurrent.futures import ThreadPoolExecutor

import grpc
from grpc_health.v1 import health, health_pb2, health_pb2_grpc

from qsc.core import config
from qsc.core.misc import logger
from qsc.core.qrlnode import QRLNode
from qsc.generated.qsc_pb2_grpc import add_PublicAPIServicer_to_server, add_AdminAPIServicer_to_server
from qsc.generated.qscmining_pb2_grpc import add_MiningAPIServicer_to_server
from qsc.generated.qscbase_pb2_grpc import add_BaseServicer_to_server
from qsc.generated.qscdebug_pb2_grpc import add_DebugAPIServicer_to_server
from qsc.services.BaseService import BaseService
from qsc.services.AdminAPIService import AdminAPIService
from qsc.services.PublicAPIService import PublicAPIService
from qsc.services.MiningAPIService import MiningAPIService
from qsc.services.DebugAPIService import DebugAPIService


def _add_health(server, service_names, serving=True):
    servicer = health.HealthServicer()
    health_pb2_grpc.add_HealthServicer_to_server(servicer, server)
    status = (health_pb2.HealthCheckResponse.SERVING if serving
              else health_pb2.HealthCheckResponse.NOT_SERVING)
    servicer.set('', status)
    for service_name in service_names:
        servicer.set(service_name, status)
    return servicer


def start_services(node: QRLNode):
    public_server = grpc.server(ThreadPoolExecutor(max_workers=config.user.public_api_threads),
                                maximum_concurrent_rpcs=config.user.public_api_max_concurrent_rpc)
    add_BaseServicer_to_server(BaseService(node), public_server)
    add_PublicAPIServicer_to_server(PublicAPIService(node), public_server)
    _add_health(public_server, ('qsc.Base', 'qsc.PublicAPI'),
                config.user.public_api_enabled)

    if config.user.public_api_enabled:
        public_server.add_insecure_port("{0}:{1}".format(config.user.public_api_host,
                                                         config.user.public_api_port))
        public_server.start()

        logger.info("grpc public service - started !")

    admin_server = grpc.server(ThreadPoolExecutor(max_workers=config.user.admin_api_threads),
                               maximum_concurrent_rpcs=config.user.admin_api_max_concurrent_rpc)
    add_AdminAPIServicer_to_server(AdminAPIService(node), admin_server)
    _add_health(admin_server, ('qsc.AdminAPI',), config.user.admin_api_enabled)

    if config.user.admin_api_enabled:
        admin_server.add_insecure_port("{0}:{1}".format(config.user.admin_api_host,
                                                        config.user.admin_api_port))
        admin_server.start()

        logger.info("grpc admin service - started !")

    mining_server = grpc.server(ThreadPoolExecutor(max_workers=config.user.mining_api_threads),
                                maximum_concurrent_rpcs=config.user.mining_api_max_concurrent_rpc)
    add_MiningAPIServicer_to_server(MiningAPIService(node), mining_server)
    _add_health(mining_server, ('qsc.MiningAPI',), config.user.mining_api_enabled)

    if config.user.mining_api_enabled:
        mining_server.add_insecure_port("{0}:{1}".format(config.user.mining_api_host,
                                                         config.user.mining_api_port))
        mining_server.start()

        logger.info("grpc mining service - started !")

    debug_server = grpc.server(ThreadPoolExecutor(max_workers=config.user.debug_api_threads),
                               maximum_concurrent_rpcs=config.user.debug_api_max_concurrent_rpc)
    add_DebugAPIServicer_to_server(DebugAPIService(node), debug_server)
    _add_health(debug_server, ('qsc.DebugAPI',), config.user.debug_api_enabled)

    if config.user.debug_api_enabled:
        debug_server.add_insecure_port("{0}:{1}".format(config.user.debug_api_host,
                                                        config.user.debug_api_port))
        debug_server.start()

        logger.info("grpc debug service - started !")

    return admin_server, public_server, mining_server, debug_server