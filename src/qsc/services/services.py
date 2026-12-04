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


class _BearerAuthInterceptor(grpc.ServerInterceptor):
    """Require a bearer token for non-health public API calls."""

    def __init__(self, token):
        self._token = token

    def intercept_service(self, continuation, handler_call_details):
        method = handler_call_details.method or ''
        if not self._token or method.startswith('/grpc.health.'):
            return continuation(handler_call_details)
        metadata = dict(handler_call_details.invocation_metadata or ())
        if metadata.get('authorization') != 'Bearer ' + self._token:
            def abort(request, context):
                context.abort(grpc.StatusCode.UNAUTHENTICATED, 'authentication required')
            return grpc.unary_unary_rpc_method_handler(abort)
        return continuation(handler_call_details)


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
        address = "{0}:{1}".format(config.user.public_api_host, config.user.public_api_port)
        tls_cert = getattr(config.user, 'public_api_tls_cert', '')
        tls_key = getattr(config.user, 'public_api_tls_key', '')
        if bool(tls_cert) != bool(tls_key):
            raise ValueError('public_api_tls_cert and public_api_tls_key must both be set')
        if tls_cert:
            with open(tls_cert, 'rb') as cert_file:
                certificate = cert_file.read()
            with open(tls_key, 'rb') as key_file:
                private_key = key_file.read()
            public_server.add_secure_port(address,
                                          grpc.ssl_server_credentials([(private_key, certificate)]))
        else:
            public_server.add_insecure_port(address)
        public_server.start()

        logger.info("grpc public service - started !")

    admin_server = grpc.server(ThreadPoolExecutor(max_workers=config.user.admin_api_threads),
                               maximum_concurrent_rpcs=config.user.admin_api_max_concurrent_rpc,
                               options=SERVER_OPTIONS)
    add_AdminAPIServicer_to_server(AdminAPIService(node), admin_server)
    _add_health(admin_server, ('qsc.AdminAPI',), config.user.admin_api_enabled)

    if config.user.admin_api_enabled:
        admin_server.add_insecure_port("{0}:{1}".format(config.user.admin_api_host,
                                                        config.user.admin_api_port))
        admin_server.start()

        logger.info("grpc admin service - started !")

    debug_server = grpc.server(ThreadPoolExecutor(max_workers=config.user.debug_api_threads),
                               maximum_concurrent_rpcs=config.user.debug_api_max_concurrent_rpc,
                               options=SERVER_OPTIONS)
    add_DebugAPIServicer_to_server(DebugAPIService(node), debug_server)
    _add_health(debug_server, ('qsc.DebugAPI',), config.user.debug_api_enabled)

    if config.user.debug_api_enabled:
        debug_server.add_insecure_port("{0}:{1}".format(config.user.debug_api_host,
                                                        config.user.debug_api_port))
        debug_server.start()

        logger.info("grpc debug service - started !")

    return admin_server, public_server, debug_server