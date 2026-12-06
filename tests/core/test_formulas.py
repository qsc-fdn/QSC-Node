# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from decimal import Decimal, ROUND_DOWN
from unittest import TestCase

from qsc.core import config
from qsc.core.misc import logger
from qsc.core.formulas import block_reward, calc_coeff, get_total_blocks, remaining_emission, tail_emission_reward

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

    def test_tail_emission_reward(self):
        config.dev.pbdata.chain.tail_emission_rate = 200  # 2% per year
        self.addCleanup(setattr, config.dev.pbdata.chain, 'tail_emission_rate', 0)
        supply = 40_000_000 * 10 ** 9  # 40M QSC in shor
        reward = tail_emission_reward(supply, config.dev)
        self.assertGreater(int(reward), 0)
        blocks_per_year = get_total_blocks(config.dev) / Decimal(config.dev.complete_emission_time_span_in_years)
        expected = Decimal(supply) * Decimal(200) / Decimal(10000) / blocks_per_year
        self.assertEqual(reward, expected.quantize(Decimal('1.'), rounding=ROUND_DOWN))

    def test_tail_emission_disabled_when_rate_zero(self):
        self.assertEqual(Decimal(0), tail_emission_reward(40_000_000 * 10 ** 9, config.dev))
