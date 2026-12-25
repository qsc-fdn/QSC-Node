# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Startup checks and helpers for the local gRPC surfaces.

Every server that can spend coins or control the node (admin, debug, wallet)
fails closed: a non-loopback bind needs TLS and a bearer token, because the
default loopback bind is the only thing that protects a plain socket.
"""
import hmac
import ipaddress
import os

import grpc

LOOPBACK_HOSTS = {'localhost'}


def _is_loopback(host: str) -> bool:
    if not host:
        return False
    if host in LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _tls_paths(cfg, name: str):
    return (getattr(cfg, '%s_api_tls_cert' % name, ''),
            getattr(cfg, '%s_api_tls_key' % name, ''))


def _token(cfg, name: str) -> str:
    return str(getattr(cfg, '%s_api_auth_token' % name, '') or '')


def validate_api_security(cfg, allow_insecure: bool = None):
    """Return unsafe API bindings; callers should refuse startup if non-empty."""
    if allow_insecure is None:
        allow_insecure = os.environ.get('QSC_ALLOW_INSECURE_API', '').lower() in (
            '1', 'true', 'yes')
    if allow_insecure:
        return []
    violations = []
    for name in ('admin', 'mining', 'debug'):
        if getattr(cfg, '%s_api_enabled' % name, False):
            host = getattr(cfg, '%s_api_host' % name, '')
            if not _is_loopback(host):
                cert, key = _tls_paths(cfg, name)
                if name == 'mining' or not (cert and key):
                    violations.append('%s API is enabled on non-loopback host %s '
                                      'without TLS' % (name, host))
                elif not _token(cfg, name):
                    violations.append('%s API is enabled on non-loopback host %s '
                                      'without an auth token' % (name, host))
    if getattr(cfg, 'public_api_enabled', False):
        host = getattr(cfg, 'public_api_host', '')
        cert, key = _tls_paths(cfg, 'public')
        if not _is_loopback(host) and not (cert and key):
            violations.append('public API is enabled without TLS on non-loopback host %s' % host)
    wallet_host = getattr(cfg, 'wallet_api_host', '')
    # An empty bind host means wildcard (:port), not loopback.
    if wallet_host == '' or not _is_loopback(wallet_host):
        cert, key = _tls_paths(cfg, 'wallet')
        if not (cert and key):
            violations.append('wallet API is enabled on non-loopback host %s '
                              'without TLS' % wallet_host)
        elif not _token(cfg, 'wallet'):
            violations.append('wallet API is enabled on non-loopback host %s '
                              'without an auth token' % wallet_host)
    proxy_host = getattr(cfg, 'grpc_proxy_host', '127.0.0.1')
    if proxy_host == '' or not _is_loopback(proxy_host):
        violations.append('gRPC proxy is bound to non-loopback host %s '
                          'without TLS or authentication' % (proxy_host or '*'))
    return violations


class BearerAuthInterceptor(grpc.ServerInterceptor):
    """Require a bearer token for every call except health checks."""

    def __init__(self, token):
        self._token = token

    def intercept_service(self, continuation, handler_call_details):
        method = handler_call_details.method or ''
        if not self._token or method.startswith('/grpc.health.'):
            return continuation(handler_call_details)
        metadata = dict(handler_call_details.invocation_metadata or ())
        if not hmac.compare_digest(str(metadata.get('authorization') or ''),
                                   'Bearer ' + self._token):
            def abort(request, context):
                context.abort(grpc.StatusCode.UNAUTHENTICATED, 'authentication required')
            return grpc.unary_unary_rpc_method_handler(abort)
        return continuation(handler_call_details)


def bind_api_port(server, cfg, name: str):
    """Bind ``<name>_api_host:port`` with TLS when a certificate is configured.

    Refuses a half-configured TLS pair instead of silently serving plaintext.
    """
    host = getattr(cfg, '%s_api_host' % name)
    port = getattr(cfg, '%s_api_port' % name)
    cert, key = _tls_paths(cfg, name)
    if bool(cert) != bool(key):
        raise ValueError('%s_api_tls_cert and %s_api_tls_key must both be set'
                         % (name, name))
    address = '{0}:{1}'.format(host, port)
    if cert:
        with open(cert, 'rb') as cert_file:
            certificate = cert_file.read()
        with open(key, 'rb') as key_file:
            private_key = key_file.read()
        return server.add_secure_port(address,
                                      grpc.ssl_server_credentials([(private_key,
                                                                    certificate)]))
    return server.add_insecure_port(address)


def warn_if_mixed_p2p(cfg):
    if not getattr(cfg, 'p2p_pq_enabled', True):
        return ['P2P transport is plaintext; set p2p_pq_enabled=true and p2p_pq_required=true']
    if not getattr(cfg, 'p2p_pq_required', True):
        return ['P2P encryption is opportunistic; set p2p_pq_required=true for strict PQ transport']
    return []
