# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

import sys

import os
import unittest.mock as mock
from unittest.mock import MagicMock

from qsc.core.misc import logger
from qsc.core.misc.DependencyChecker import DependencyChecker

logger.initialize_default()


class TestDependencyChecker(TestCase):
    def __init__(self, *args, **kwargs):
        super(TestDependencyChecker, self).__init__(*args, **kwargs)

    def test_check(self):
        with mock.patch('sys.exit'):
            sys.exit = MagicMock()
            DependencyChecker.check()

    def test_check_fail(self):
        with mock.patch('sys.exit') as mock_exit:
            test_path = os.path.dirname(os.path.abspath(__file__))
            dummy_path = os.path.join(test_path, "..", "data", 'misc', 'dummy_requirements.txt')
            with mock.patch.object(DependencyChecker, '_get_requirements_path', return_value=dummy_path):
                DependencyChecker.check()
                mock_exit.assert_called()
