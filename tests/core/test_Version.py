# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
from unittest import TestCase

from qsc.core import config
from qsc.core.misc import logger

logger.initialize_default()


class TestVersion(TestCase):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    def test_version(self):
        print(config.dev.version)