# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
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
