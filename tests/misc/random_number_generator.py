# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
import hashlib

from qsc.core.misc import logger

logger.initialize_default()


class RNG(object):
    """
    A naive implementaiton of RNG
    WARNING: Only for unit testing.
    """
    @staticmethod
    def generate(prf_seed: bytes, seq: int) -> bytes:
        prf = prf_seed
        for i in range(seq):
            prf = hashlib.shake_256(prf).digest(32)

        return bytes(prf)