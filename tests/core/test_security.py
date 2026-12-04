# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from qsc.core.security import validate_api_security


class TestSecurityConfig(TestCase):
    def _cfg(self, host='127.0.0.1', enabled=True):
        return SimpleNamespace(admin_api_enabled=enabled, admin_api_host=host,
                               mining_api_enabled=enabled, mining_api_host=host,
                               debug_api_enabled=enabled, debug_api_host=host,
                               public_api_enabled=True, public_api_host='127.0.0.1',
                               public_api_tls_cert='', public_api_tls_key='',
                               wallet_api_host='127.0.0.1')

    def test_loopback_apis_are_allowed(self):
        with patch.dict('os.environ', {'QSC_ALLOW_INSECURE_API': ''}):
            self.assertEqual([], validate_api_security(self._cfg()))

    def test_public_admin_api_is_rejected(self):
        with patch.dict('os.environ', {'QSC_ALLOW_INSECURE_API': ''}):
            violations = validate_api_security(self._cfg('0.0.0.0'))
            self.assertEqual(3, len(violations))

    def test_insecure_override_is_explicit(self):
        with patch.dict('os.environ', {'QSC_ALLOW_INSECURE_API': '1'}):
            self.assertEqual([], validate_api_security(self._cfg('0.0.0.0')))

    def test_wallet_api_must_be_loopback(self):
        cfg = self._cfg('127.0.0.1')
        cfg.wallet_api_host = '0.0.0.0'
        with patch.dict('os.environ', {'QSC_ALLOW_INSECURE_API': ''}):
            self.assertEqual(1, len(validate_api_security(cfg)))

    def test_public_api_requires_tls_when_non_loopback(self):
        cfg = self._cfg('127.0.0.1')
        cfg.public_api_host = '0.0.0.0'
        with patch.dict('os.environ', {'QSC_ALLOW_INSECURE_API': ''}):
            self.assertEqual(1, len(validate_api_security(cfg)))
            cfg.public_api_tls_cert = '/tmp/cert'
            cfg.public_api_tls_key = '/tmp/key'
            self.assertEqual([], validate_api_security(cfg))
