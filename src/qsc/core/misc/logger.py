# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.

import sys
import logging
import re
import traceback

import os

import structlog
from colorlog import ColoredFormatter
from logging.handlers import RotatingFileHandler

LOG_NAME = 'qsc'

LOG_MAXBYTES = 100 * 1024 * 1024
LOG_FORMAT_FULL = '%(asctime)s - %(levelname)s -  %(message)s'
LOG_FORMAT_SMALL = '%(asctime)s - %(message)s'

logger = logging.getLogger(LOG_NAME)
_json_logging = False
_sentry_initialized = False


def json_formatter():
    shared_processors = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt='iso', utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]
    structlog.configure(
        processors=shared_processors + [structlog.processors.JSONRenderer()],
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )
    return structlog.stdlib.ProcessorFormatter(
        processor=structlog.processors.JSONRenderer(),
        foreign_pre_chain=shared_processors)


def initialize_sentry():
    global _sentry_initialized
    dsn = os.environ.get('SENTRY_DSN', '').strip()
    if not dsn or _sentry_initialized:
        return False
    try:
        import sentry_sdk
        from sentry_sdk.integrations.logging import LoggingIntegration
        try:
            traces_sample_rate = float(os.environ.get('SENTRY_TRACES_SAMPLE_RATE', '0'))
        except ValueError:
            traces_sample_rate = 0.0
        sentry_sdk.init(
            dsn=dsn,
            environment=os.environ.get('SENTRY_ENVIRONMENT', 'production'),
            integrations=[LoggingIntegration(level=logging.INFO,
                                             event_level=logging.ERROR)],
            traces_sample_rate=traces_sample_rate,
        )
        _sentry_initialized = True
        return True
    except Exception as exc:  # pragma: no cover - optional external integration
        logger.warning('Sentry initialization failed: %s', exc)
        return False


# TODO: Use configuration file instead. Example https://fangpenlin.com/posts/2012/08/26/good-logging-practice-in-python/

def initialize_default(force_console_output=False, log_level=logging.DEBUG, json_logs=None):
    global _json_logging
    logging_target = sys.stderr
    if sys.flags.interactive or force_console_output:
        logger.setLevel(log_level)
        logging_target = sys.stdout

    _json_logging = (os.environ.get('QSC_LOG_JSON', '').lower() in ('1', 'true', 'yes')
                     if json_logs is None else bool(json_logs))
    handler = logging.StreamHandler(logging_target)
    handler.setFormatter(json_formatter() if _json_logging
                         else logging.Formatter(LOG_FORMAT_FULL, None))
    if _redaction_enabled():
        handler.addFilter(RedactionFilter())
    logger.addHandler(handler)
    set_unhandled_exception_handler()
    return handler


class RedactionFilter(logging.Filter):
    """Mask peer identities, addresses and hashes before a record is written.

    Opt in with ``log_redaction = true`` in ``config.yml`` (or
    ``QSC_LOG_REDACT=1``). The node still needs the full values while it runs;
    this only keeps them out of logs shipped to a shared or long-lived store.
    """

    _IPV4 = re.compile(r'\b(?:\d{1,3}\.){3}\d{1,3}\b')
    _HEX = re.compile(r'\b[0-9a-fA-F]{64,}\b')

    def filter(self, record):
        try:
            message = record.getMessage()
        except Exception:
            return True
        redacted = self._IPV4.sub('<redacted-ip>', message)
        redacted = self._HEX.sub('<redacted-hash>', redacted)
        if redacted != message:
            record.msg = redacted
            record.args = ()
        return True


def _redaction_enabled() -> bool:
    if os.environ.get('QSC_LOG_REDACT', '').lower() in ('1', 'true', 'yes'):
        return True
    try:
        from qsc.core import config
        return bool(getattr(config.user, 'log_redaction', False))
    except Exception:
        return False


def log_to_file(filename):
    dir_path = os.path.dirname(os.path.realpath(filename))
    os.makedirs(dir_path, exist_ok=True)
    handler = RotatingFileHandler(filename,
                                  mode='a',
                                  maxBytes=LOG_MAXBYTES,
                                  backupCount=2,
                                  encoding=None,
                                  delay=0)
    if _json_logging:
        handler.setFormatter(json_formatter())
    handler.setLevel(logging.DEBUG)
    if _redaction_enabled():
        handler.addFilter(RedactionFilter())
    logger.addHandler(handler)
    return handler


def _unhandled_exception(etype, value, tb):
    tmp = ['Unhandled exception!\n']
    tmp.extend(traceback.format_exception(etype, value, tb))
    logger.fatal(''.join(tmp))


def set_unhandled_exception_handler():
    sys.excepthook = _unhandled_exception


def get_colors(format_string):
    return ColoredFormatter(
        "%(log_color)s" + format_string,
        datefmt=None,
        reset=True,
        log_colors={
            'DEBUG': 'cyan',
            'INFO': 'white',
            'WARNING': 'yellow',
            'ERROR': 'red',
            'CRITICAL': 'red,bg_white',
        },
        secondary_log_colors={},
        style='%'
    )


def set_colors(enable_colors, formatting):
    if _json_logging:
        return
    for h in logger.handlers:
        if enable_colors and isinstance(h, logging.StreamHandler):
            h.setFormatter(get_colors(formatting))
        else:
            h.setFormatter(logging.Formatter(formatting))


def debug(msg, *args, **kwargs):
    logger.debug(repr(msg)[1:-1], *args, **kwargs)


def info(msg, *args, **kwargs):
    try:
        logger.info(repr(msg)[1:-1], *args, **kwargs)
    except Exception:
        raise Exception


def warning(msg, *args, **kwargs):
    logger.warning(repr(msg)[1:-1], *args, **kwargs)


def error(msg, *args, **kwargs):
    logger.error(repr(msg)[1:-1], *args, **kwargs)


def exception(e):
    error_str = traceback.format_exception(None, e, e.__traceback__)
    logger.error(''.join(error_str))


def fatal(msg, *args, **kwargs):
    logger.fatal(repr(msg)[1:-1], *args, **kwargs)