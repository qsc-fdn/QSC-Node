# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import ipaddress
import os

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
                violations.append('%s API is enabled on non-loopback host %s' % (name, host))
    if getattr(cfg, 'public_api_enabled', False):
        host = getattr(cfg, 'public_api_host', '')
        tls_cert = getattr(cfg, 'public_api_tls_cert', '')
        tls_key = getattr(cfg, 'public_api_tls_key', '')
        if not _is_loopback(host) and not (tls_cert and tls_key):
            violations.append('public API is enabled without TLS on non-loopback host %s' % host)
    wallet_host = getattr(cfg, 'wallet_api_host', '')
    if wallet_host and not _is_loopback(wallet_host):
        violations.append('wallet API is enabled on non-loopback host %s' % wallet_host)
    return violations


def warn_if_mixed_p2p(cfg):
    if not getattr(cfg, 'p2p_pq_enabled', True):
        return ['P2P transport is plaintext; set p2p_pq_enabled=true and p2p_pq_required=true']
    if not getattr(cfg, 'p2p_pq_required', True):
        return ['P2P encryption is opportunistic; set p2p_pq_required=true for strict PQ transport']
    return []
