# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import datetime
import decimal
from decimal import Decimal
from qsc.core.config import DevConfig


def get_total_blocks(dev_config: DevConfig):
    START_DATE = datetime.datetime(2018, 4, 1, 0, 0, 0)
    END_DATE = datetime.datetime(2018 + dev_config.complete_emission_time_span_in_years, 4, 1, 0, 0, 0)
    c = END_DATE - START_DATE
    TOTAL_SECONDS = c.days * 86400 + c.seconds
    total_blocks = divmod(TOTAL_SECONDS, dev_config.block_timing_in_seconds)[0]

    # At 1 block per minute
    return Decimal(total_blocks)


def calc_coeff(dev_config: DevConfig) -> Decimal:
    """
    block reward calculation. Decay curve: 200 years

    >>> from qsc.core import config
    >>> calc_coeff(config.dev)
    Decimal('1.702633800927926271171240670E-7')
    """
    return dev_config.coin_remaining_at_genesis.ln() / get_total_blocks(dev_config)


def remaining_emission(block_n, dev_config: DevConfig) -> Decimal:
    # TODO: This is more related to the way QRL works.. Move to another place
    """
    calculate remaining emission at block_n: N=total initial coin supply, coeff = decay constant
    need to use decimal as floating point not precise enough on different platforms..
    :param block_n:
    :return:

    >>> from qsc.core import config
    >>> remaining_emission(0, config.dev)
    Decimal('60000000000000000')
    >>> remaining_emission(1, config.dev)
    Decimal('59999989784198064')
    >>> remaining_emission(2, config.dev)
    Decimal('59999979568397867')
    >>> remaining_emission(100, config.dev)
    Decimal('59998978428416279')
    """

    coeff = calc_coeff(dev_config)
    return (dev_config.coin_remaining_at_genesis * dev_config.shor_per_quanta * Decimal(-coeff * block_n).exp()) \
        .quantize(Decimal('1.'), rounding=decimal.ROUND_DOWN)


def block_reward(block_number: int, dev_config: DevConfig) -> Decimal:
    """
    :return: Block reward in shors for block number

    The full remaining-emission decay is paid to the miner; the genesis coinbase
    (block 0) is ``supplied_coins`` instead. The emission pool therefore adds
    exactly ``coin_remaining_at_genesis`` over the complete emission period.

    >>> from qsc.core import config
    >>> block_reward(1, config.dev)
    Decimal('10215801936')
    >>> block_reward(2, config.dev)
    Decimal('10215800197')
    >>> block_reward(3, config.dev)
    Decimal('10215798457')
    >>> N = 40
    >>> tmp_sum = sum(block_reward(b, config.dev) for b in range(1, N))
    >>> tmp_est = remaining_emission(0, config.dev) - remaining_emission(N-1, config.dev)
    >>> tmp_est - tmp_sum
    Decimal('0')
    """
    reward = remaining_emission(block_number - 1, dev_config) - remaining_emission(block_number, dev_config)
    return reward.quantize(Decimal('1.'), rounding=decimal.ROUND_DOWN)


def tail_emission_reward(total_coin_supply: int, dev_config: DevConfig) -> Decimal:
    """Perpetual tail emission: an annual inflation of the current supply.

    ``tail_emission_rate`` is in basis points (200 = 2% per year) and is applied
    to ``total_coin_supply`` (in shor), distributed across the blocks of a year.
    This is additive to, and unbounded by, the main 60M emission decay.
    """
    rate_bps = int(getattr(dev_config, 'tail_emission_rate', 0) or 0)
    if rate_bps <= 0:
        return Decimal(0)
    blocks_per_year = get_total_blocks(dev_config) / Decimal(dev_config.complete_emission_time_span_in_years)
    reward = Decimal(int(total_coin_supply)) * Decimal(rate_bps) / Decimal(10000) / blocks_per_year
    return reward.quantize(Decimal('1.'), rounding=decimal.ROUND_DOWN)
