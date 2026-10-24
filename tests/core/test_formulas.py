# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from decimal import Decimal
from unittest import TestCase

from qsc.core import config
from qsc.core.misc import logger
from qsc.core.formulas import block_reward, calc_coeff, get_total_blocks, remaining_emission

logger.initialize_default()


class TestFormulas(TestCase):
    def __init__(self, *args, **kwargs):
        super(TestFormulas, self).__init__(*args, **kwargs)

    def test_calc_coeff(self):
        self.assertEqual(calc_coeff(config.dev), Decimal('1.702633800927926271171240670E-7'))
        # TODO: Test more values

    def test_remaining_emission(self):
        logger.info(remaining_emission(100, config.dev))
        self.assertEqual(remaining_emission(100, config.dev), Decimal('59998978428416279'))
        # TODO: Test more values

    def test_block_reward_full_emission(self):
        self.assertEqual(block_reward(1, config.dev), Decimal('10215801936'))
        self.assertEqual(block_reward(2, config.dev), Decimal('10215800197'))
        total_blocks = int(get_total_blocks(config.dev))
        # The decay leaves under 2 QRL unemitted after 200 years.
        self.assertLess(remaining_emission(total_blocks, config.dev), Decimal(2 * 10 ** 9))
        emitted = remaining_emission(0, config.dev) - remaining_emission(total_blocks, config.dev)
        self.assertEqual(emitted, Decimal('59999999000000000'))
