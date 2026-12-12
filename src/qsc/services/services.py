# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from concurrent.futures import ThreadPoolExecutor

import grpc
from grpc_health.v1 import health, health_pb2, health_pb2_grpc

from qsc.core import config
from qsc.core.misc import logger
from qsc.core.misc.grpc_config import SERVER_OPTIONS
from qsc.core.qrlnode import QRLNode
from qsc.core.security import BearerAuthInterceptor, bind_api_port
from qsc.generated.qsc_pb2_grpc import add_PublicAPIServicer_to_server, add_AdminAPIServicer_to_server
from qsc.generated.qscbase_pb2_grpc import add_BaseServicer_to_server
from qsc.generated.qscdebug_pb2_grpc import add_DebugAPIServicer_to_server
from qsc.services.BaseService import BaseService
from qsc.services.AdminAPIService import AdminAPIService
from qsc.services.PublicAPIService import PublicAPIService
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


# Kept under the old private name: callers and tests import it here.
_BearerAuthInterceptor = BearerAuthInterceptor


def start_services(node: QRLNode):
    auth_token = getattr(config.user, 'public_api_auth_token', '')
    public_interceptors = [_BearerAuthInterceptor(auth_token)] if auth_token else None
    public_server = grpc.server(ThreadPoolExecutor(max_workers=config.user.public_api_threads),
                                maximum_concurrent_rpcs=config.user.public_api_max_concurrent_rpc,
                                options=SERVER_OPTIONS,
                                interceptors=public_interceptors or ())
    add_BaseServicer_to_server(BaseService(node), public_server)
    add_PublicAPIServicer_to_server(PublicAPIService(node), public_server)
    _add_health(public_server, ('qsc.Base', 'qsc.PublicAPI'),
                config.user.public_api_enabled)

    if config.user.public_api_enabled:
        bind_api_port(public_server, config.user, 'public')
        public_server.start()

        logger.info("grpc public service - started !")

    admin_token = getattr(config.user, 'admin_api_auth_token', '')
    admin_server = grpc.server(ThreadPoolExecutor(max_workers=config.user.admin_api_threads),
                               maximum_concurrent_rpcs=config.user.admin_api_max_concurrent_rpc,
                               options=SERVER_OPTIONS,
                               interceptors=[BearerAuthInterceptor(admin_token)]
                               if admin_token else ())
    add_AdminAPIServicer_to_server(AdminAPIService(node), admin_server)
    _add_health(admin_server, ('qsc.AdminAPI',), config.user.admin_api_enabled)

    if config.user.admin_api_enabled:
        bind_api_port(admin_server, config.user, 'admin')
        admin_server.start()

        logger.info("grpc admin service - started !")

    debug_token = getattr(config.user, 'debug_api_auth_token', '')
    debug_server = grpc.server(ThreadPoolExecutor(max_workers=config.user.debug_api_threads),
                               maximum_concurrent_rpcs=config.user.debug_api_max_concurrent_rpc,
                               options=SERVER_OPTIONS,
                               interceptors=[BearerAuthInterceptor(debug_token)]
                               if debug_token else ())
    add_DebugAPIServicer_to_server(DebugAPIService(node), debug_server)
    _add_health(debug_server, ('qsc.DebugAPI',), config.user.debug_api_enabled)

    if config.user.debug_api_enabled:
        bind_api_port(debug_server, config.user, 'debug')
        debug_server.start()

        logger.info("grpc debug service - started !")

    return admin_server, public_server, debug_server