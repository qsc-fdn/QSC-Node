# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
import json
import logging
from unittest import TestCase
from unittest.mock import patch

from qsc.core.misc import logger


class TestLogging(TestCase):
    def test_json_formatter_emits_structured_record(self):
        record = logging.LogRecord('qsc', logging.INFO, __file__, 1,
                                   'hello %s', ('world',), None)
        payload = json.loads(logger.json_formatter().format(record))
        self.assertEqual('hello world', payload['event'])
        self.assertEqual('info', payload['level'])
        self.assertEqual('qsc', payload['logger'])

    def test_sentry_is_disabled_without_dsn(self):
        with patch.dict('os.environ', {'SENTRY_DSN': ''}):
            self.assertFalse(logger.initialize_sentry())
