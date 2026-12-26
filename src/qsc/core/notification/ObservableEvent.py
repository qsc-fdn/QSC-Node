# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.


class ObservableEvent(object):
    def __init__(self, event_id):
        self._event_id = event_id

    def func_name(self):
        # FIXME: Adaptation to align with legacy message, refactor
        return self._event_id