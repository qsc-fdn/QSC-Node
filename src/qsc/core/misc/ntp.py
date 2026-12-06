# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.

from time import time

from ntplib import NTPClient
from tenacity import (RetryError, Retrying, retry_if_exception_type,
                      stop_after_attempt, wait_exponential)

from qsc.core import config
from qsc.core.misc import logger

NTP_VERSION = 3
NTP_RETRIES = 6
drift = None
last_refresh = 0


def get_ntp_response():
    servers = list(config.user.ntp_servers)
    if not servers:
        return None
    retryer = Retrying(
        stop=stop_after_attempt(NTP_RETRIES),
        wait=wait_exponential(multiplier=0.2, max=2),
        retry=retry_if_exception_type(Exception),
        reraise=False,
    )
    try:
        for attempt in retryer:
            with attempt:
                ntp_server = servers[(attempt.retry_state.attempt_number - 1) % len(servers)]
                response = NTPClient().request(
                    ntp_server, version=NTP_VERSION,
                    timeout=config.user.ntp_request_timeout)
                if response is None:
                    raise RuntimeError('empty NTP response')
                return response
    except RetryError:
        pass
    logger.warning('Could not contact NTP servers after %d retries; using the system clock',
                   NTP_RETRIES)
    return None


def getNTP():
    ntp_timestamp = 0
    response = get_ntp_response()
    if response:
        ntp_timestamp = int(response.tx_time)
    return ntp_timestamp


def setDrift():
    global drift, last_refresh
    response = get_ntp_response()
    if not response:
        drift = 0.0
        last_refresh = int(time())
        return False
    drift = response.offset
    last_refresh = drift + int(time())
    return True


def getTime():
    """
    :return:
    :rtype: int

    >>> getTime() is not None
    True
    """
    global drift, last_refresh

    if drift is None:
        setDrift()

    curr_time = int(drift + time())

    if curr_time - last_refresh > config.user.ntp_refresh:
        setDrift()

    return curr_time