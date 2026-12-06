# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from qsc.services.services import _BearerAuthInterceptor


class TestBearerAuthInterceptor(TestCase):
    def test_missing_token_aborts(self):
        interceptor = _BearerAuthInterceptor('secret')
        details = SimpleNamespace(method='/qsc.PublicAPI/GetNodeState', invocation_metadata=())
        handler = interceptor.intercept_service(lambda _: None, details)
        context = Mock()
        handler.unary_unary(None, context)
        context.abort.assert_called_once()

    def test_valid_token_passes_through(self):
        interceptor = _BearerAuthInterceptor('secret')
        details = SimpleNamespace(method='/qsc.PublicAPI/GetNodeState',
                                  invocation_metadata=(('authorization', 'Bearer secret'),))
        sentinel = object()
        self.assertIs(sentinel, interceptor.intercept_service(lambda _: sentinel, details))

    def test_health_checks_are_exempt(self):
        interceptor = _BearerAuthInterceptor('secret')
        details = SimpleNamespace(method='/grpc.health.v1.Health/Check', invocation_metadata=())
        sentinel = object()
        self.assertIs(sentinel, interceptor.intercept_service(lambda _: sentinel, details))
