# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.

from typing import Callable

from qsc.core.misc import logger


class Observable(object):
    def __init__(self, source):
        # FIXME: Add mutexes
        self.source = source
        self._observers = dict()

    @property
    def observers_count(self):
        return len(self._observers)

    def register(self, message_type, func: Callable):
        # FIXME: Add mutexes
        self._observers.setdefault(message_type, []).append(func)

    def notify(self, message, force_delivery=False):
        # FIXME: Add mutexes
        observers = self._observers.get(message.func_name, [])

        if force_delivery and not observers:
            raise RuntimeError("Observer not registered for: %s" % message.func_name)

        for o in observers:
            try:
                o(self.source, message)
            except Exception as e:
                logger.debug("[%s] executing %s", self.source, message)
                logger.exception(e)