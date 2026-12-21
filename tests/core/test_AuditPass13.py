# coding=utf-8
"""Regression tests for D-15 to D-18: PoS timing and liveness accounting."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core import config, pos
from qsc.core.Miner import Miner
from qsc.core.node import BlockProcessor


class TestPoSTiming(TestCase):
    def setUp(self):
        self.parent = SimpleNamespace(block_number=10, timestamp=1000)
        self.previous = (
            config.user.pos_block_interval,
            config.user.pos_enabled,
        )
        config.user.pos_block_interval = 60
        config.user.pos_enabled = True
        self.addCleanup(setattr, config.user, 'pos_block_interval',
                        self.previous[0])
        self.addCleanup(setattr, config.user, 'pos_enabled', self.previous[1])

    def _miner(self):
        miner = Miner.__new__(Miner)
        miner._pos_scheduled = False
        miner._pos_round = None
        miner._pos_timer = None
        miner._pos_submit_at = None
        miner._mining_block = None
        return miner

    def test_received_at_nominal_slot_selects_round_zero(self):
        miner = self._miner()
        with patch('qsc.core.Miner.ntp.getTime', return_value=1000):
            self.assertEqual(0, miner._current_round(self.parent))
        with patch('qsc.core.Miner.ntp.getTime', return_value=1059):
            self.assertEqual(0, miner._current_round(self.parent))

    def test_round_one_waits_for_propagation_grace(self):
        miner = self._miner()
        # Round 0 keeps the height through the propagation grace after the slot.
        self.assertEqual(0, miner._current_round(self.parent, now=1060))
        self.assertEqual(0, miner._current_round(self.parent, now=1069))
        self.assertEqual(1, miner._current_round(self.parent, now=1070))

    def test_fallback_boundary_is_aligned_to_slot(self):
        miner = self._miner()
        self.assertEqual(1070, miner.next_round_boundary(self.parent, now=1005))
        self.assertEqual(1130, miner.next_round_boundary(self.parent, now=1071))
        self.assertEqual(69.0, miner.seconds_to_next_boundary(self.parent, now=1001))

    def test_capped_round_horizon_schedules_one_interval_not_busy_loop(self):
        miner = self._miner()
        self.assertEqual(7060, miner.next_round_boundary(self.parent, now=7000))
        self.assertEqual(60.0, miner.seconds_to_next_boundary(self.parent, now=7000))

    def test_monitor_reschedules_to_next_boundary(self):
        processor = BlockProcessor.__new__(BlockProcessor)
        processor.miner_timer = None
        processor.chain_manager = Mock()
        processor.chain_manager.last_block = self.parent
        processor.miner = Mock()
        processor.miner.seconds_to_next_boundary.return_value = 55.0
        handle = Mock()
        with patch('qsc.core.node.reactor.callLater', return_value=handle) as call:
            processor._schedule_miner_tick()
        call.assert_called_once_with(55.0, processor.monitor_miner)
        self.assertIs(handle, processor.miner_timer)

    def test_on_time_round_one_fallback_counts_as_liveness_miss(self):
        validator = SimpleNamespace(address=b'\x01' * 32, key_id='v1')
        parent = SimpleNamespace(block_number=10, timestamp=1000,
                                 prev_headerhash=b'', headerhash=b'p')
        block = SimpleNamespace(block_number=11, timestamp=1062,
                                prev_headerhash=b'p', headerhash=b'b',
                                blockheader=SimpleNamespace(block_number=11, round=1))
        chain = Mock()
        chain.last_block = block
        chain.get_block.side_effect = lambda h: parent if h == b'p' else None
        with patch('qsc.core.pos.proposer_for', return_value=validator):
            self.assertEqual(1, pos.missed_proposals(chain, validator.address))

    def test_liveness_count_does_not_depend_on_local_block_interval(self):
        validator = SimpleNamespace(address=b'\x01' * 32, key_id='v1')
        parent = SimpleNamespace(block_number=10, timestamp=1000,
                                 prev_headerhash=b'', headerhash=b'p')
        block = SimpleNamespace(block_number=11, timestamp=1062,
                                prev_headerhash=b'p', headerhash=b'b',
                                blockheader=SimpleNamespace(block_number=11, round=1))
        chain = Mock()
        chain.last_block = block
        chain.get_block.side_effect = lambda h: parent if h == b'p' else None
        counts = []
        with patch('qsc.core.pos.proposer_for', return_value=validator):
            for interval in (5, 600):
                config.user.pos_block_interval = interval
                counts.append(pos.missed_proposals(chain, validator.address))
        self.assertEqual([1, 1], counts)
