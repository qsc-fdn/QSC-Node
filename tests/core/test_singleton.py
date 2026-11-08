# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.core.Singleton import Singleton


class TestSingleton(TestCase):
    def test_instances_are_per_class_and_resettable(self):
        class First(metaclass=Singleton):
            pass

        class Second(metaclass=Singleton):
            pass

        first = First()
        self.assertIs(first, First())
        self.assertIsNot(first, Second())
        First.reset()
        self.assertIsNot(first, First())
