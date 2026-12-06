# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from qsc.core.misc import ntp, logger
from qsc.core.misc.ntp import getNTP, get_ntp_response, setDrift, getTime

logger.initialize_default()


class TestNTP(TestCase):
    def setUp(self):
        self._drift = ntp.drift
        self._last_refresh = ntp.last_refresh
        ntp.drift = 0
        ntp.last_refresh = 0

    def tearDown(self):
        ntp.drift = self._drift
        ntp.last_refresh = self._last_refresh

    def test_getNTP(self):
        with patch('qsc.core.misc.ntp.NTPClient.request',
                   return_value=SimpleNamespace(tx_time=1700000000)):
            self.assertEqual(1700000000, getNTP())

    def test_get_ntp_response(self):
        response = SimpleNamespace(tx_time=1700000000, offset=1.5)
        with patch('qsc.core.misc.ntp.NTPClient.request', return_value=response):
            self.assertIs(response, get_ntp_response())

    def test_set_drift_uses_ntp_offset(self):
        with patch('qsc.core.misc.ntp.NTPClient.request',
                   return_value=SimpleNamespace(offset=1.5)):
            self.assertTrue(setDrift())
            self.assertEqual(1.5, ntp.drift)

    def test_getTime(self):
        with patch('qsc.core.misc.ntp.NTPClient.request',
                   return_value=SimpleNamespace(offset=0.0)):
            self.assertIsNotNone(getTime())

    def test_fallback_to_system_clock(self):
        with patch.object(ntp, 'NTP_RETRIES', 1), \
                patch('qsc.core.misc.ntp.NTPClient.request', side_effect=OSError('offline')):
            self.assertFalse(setDrift())
            self.assertEqual(0.0, ntp.drift)
            self.assertGreater(getTime(), 0)
