# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Regression tests for the eighteenth audit review (D-20 to D-27)."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from qsc.core import config, finality, pos
from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.genesis_state import (genesis_allocation_total,
                                    validate_genesis_allocation)
from qsc.core.validator_registry import MAX_VALIDATORS
from qsc.generated import qsc_pb2

SHOR = 10 ** 9


def _genesis(total_qsc, staked_entries=()):
    block = qsc_pb2.Block()
    zero = block.genesis_balance.add()
    zero.address = b'\x00' * 32
    zero.balance = int(total_qsc) * SHOR
    for address, amount in staked_entries:
        entry = block.genesis_balance.add()
        entry.address = bytes(address)
        entry.staked_balance = int(amount) * SHOR
    return SimpleNamespace(pbdata=block, headerhash=b'\x99' * 32)


def _vote(key_id, height, headerhash, algorithm='ml_dsa_44'):
    return SimpleNamespace(height=height, headerhash=headerhash,
                           key_id=key_id, algorithm=algorithm,
                           signature=b'sig', timestamp=0)


class TestAuditPass18(TestCase):
    def test_genesis_allocation_over_cap_is_rejected(self):
        dev = config.DevConfig.create(None, b'k', b'h', 0, ignore_check=True,
                                      ignore_singleton=True)
        block = _genesis(100_000_001)
        self.assertFalse(validate_genesis_allocation(block, dev))

    def test_genesis_staked_allocation_counts_toward_cap(self):
        dev = config.DevConfig.create(None, b'k', b'h', 0, ignore_check=True,
                                      ignore_singleton=True)
        block = _genesis(100_000_000, [(b'\x01' * 32, 3_000)])
        self.assertEqual(100_003_000 * SHOR, genesis_allocation_total(block))
        self.assertFalse(validate_genesis_allocation(block, dev))

    def test_legacy_mainnet_genesis_is_exempt(self):
        from qsc.core.GenesisBlock import GenesisBlock
        block = GenesisBlock()
        self.assertTrue(validate_genesis_allocation(block, config.dev))

    def test_validator_capacity_matches_100k_bond(self):
        self.assertEqual(1400, MAX_VALIDATORS)
        self.assertLessEqual(400 * pos.MIN_STAKE_100K,
                             100_000_000 * SHOR)

    def test_build_certificate_keeps_drawn_attester_above_threshold(self):
        height = 100
        headerhash = b'\x02' * 32
        keyring = {'bonded': {'algorithm': 'ml_dsa_44'},
                   'attester': {'algorithm': 'ml_dsa_44'}}
        weights = {'bonded': pos.MIN_STAKE, 'attester': 0}
        cert = finality.build_certificate(
            height, headerhash,
            [_vote('bonded', height, headerhash),
             _vote('attester', height, headerhash)],
            keyring, verify=False, committee={'bonded': 1},
            weights=weights, attester_set={'attester'})
        self.assertEqual(['bonded'], [e['key_id'] for e in cert['signers']])
        self.assertEqual(['attester'], [e['key_id'] for e in cert['attesters']])

    def test_certificate_size_cap_applies_after_activation(self):
        height = pos.PARAMETER_FIX_ACTIVATION_HEIGHT
        headerhash = b'\x03' * 64
        keyring = {'s': {'algorithm': 'ml_dsa_44'}}
        weights = {'s': pos.MIN_STAKE_100K}
        big = SimpleNamespace(height=height, headerhash=headerhash,
                              key_id='s', algorithm='ml_dsa_44',
                              signature=b'x' * (pos.MAX_CERTIFICATE_BYTES + 1),
                              timestamp=0)
        with self.assertRaises(finality.FinalityError):
            finality.build_certificate(height, headerhash, [big], keyring,
                                       verify=False, weights=weights)

    def test_no_attester_pays_full_pool_to_bonded_after_activation(self):
        pool_seen = []
        attester_seen = []
        chain = SimpleNamespace(
            attester_addresses=lambda parent, cert: [],
            get_pending_reward_at_hash=lambda h, a: 0,
            get_delegation_book_at_hash=lambda h: qsc_pb2.DelegationBook(),
        )

        def fake_bonded(validators, bonded_pool, *args, **kwargs):
            pool_seen.append(bonded_pool)
            return []

        def fake_attester(addresses, amount, *args, **kwargs):
            attester_seen.append(amount)
            return []

        with patch('qsc.core.pos.validators_from_registry', return_value=[]), \
                patch('qsc.core.pos.attester_distribution', side_effect=fake_bonded), \
                patch('qsc.core.pos.attester_only_distribution', side_effect=fake_attester):
            for parent_height in (pos.PARAMETER_FIX_ACTIVATION_HEIGHT - 2,
                                  pos.PARAMETER_FIX_ACTIVATION_HEIGHT - 1):
                parent = SimpleNamespace(block_number=parent_height, headerhash=b'h')
                ChainManager.expected_coinbase_rewards(chain, parent, 10_000, b'')
        pool = 10_000 * pos.ATTESTER_FRACTION_BPS // 10000
        bonded_before, _ = pos.attester_only_split(pool)
        self.assertEqual([bonded_before, pool], pool_seen)
        self.assertEqual([pool - bonded_before], attester_seen)

    def test_base_fee_floor_after_activation(self):
        chain = SimpleNamespace(
            get_block_size_limit=lambda parent, dev: 8 * 1024 * 1024)
        for height, expected in ((pos.PARAMETER_FIX_ACTIVATION_HEIGHT - 2, 0),
                                 (pos.PARAMETER_FIX_ACTIVATION_HEIGHT - 1,
                                  pos.BASE_FEE_MIN)):
            parent = SimpleNamespace(block_number=height, size=1024,
                                     blockheader=SimpleNamespace(base_fee=0))
            self.assertEqual(expected,
                             ChainManager.next_base_fee(chain, parent))

    def test_future_block_uses_header_tolerance(self):
        dev = config.DevConfig.create(None, b'k', b'h', 0, ignore_check=True,
                                      ignore_singleton=True)
        with patch('qsc.core.Block.ntp.getTime', return_value=1000):
            block = SimpleNamespace(timestamp=1020)
            self.assertFalse(Block.is_future_block(block, dev))
            block.timestamp = 1031
            self.assertTrue(Block.is_future_block(block, dev))

    def test_ignored_yaml_unbonding_field_is_dropped(self):
        defaults = {'stake_unbonding_blocks': 100}
        normalized = config.validate_config_values(
            {'stake_unbonding_blocks': 5}, defaults)
        self.assertEqual(100, normalized['stake_unbonding_blocks'])
