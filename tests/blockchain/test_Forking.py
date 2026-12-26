# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
from unittest import TestCase

from qsc.core.misc import logger

logger.initialize_default()


class TestBlockchain(TestCase):
    def __init__(self, *args, **kwargs):
        super(TestBlockchain, self).__init__(*args, **kwargs)



