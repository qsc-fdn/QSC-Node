# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
from qsc.generated import qsclegacy_pb2


class P2PBaseObserver(object):
    def __init__(self):
        pass

    @staticmethod
    def _validate_message(message: qsclegacy_pb2.LegacyMessage, expected_func_name):
        if message.func_name != expected_func_name:
            raise ValueError("Invalid func_name")

    def new_channel(self, channel):
        pass