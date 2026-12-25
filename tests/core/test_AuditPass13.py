# coding=utf-8
"""Regression tests for D-15 to D-18: PoS timing and liveness accounting."""
import threading
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core import config, pos
from qsc.core.Miner import Miner
from qsc.core.node import BlockProcessor


class TestRoundZeroCertificateRetry(TestCase):
    """LC-01: round 0 must retry when quorum votes arrive after the parent."""

    def setUp(self):
        self.parent = SimpleNamespace(block_number=10, timestamp=1000,
                                      prev_headerhash=b'', headerhash=b'p' * 32)
        defaults = {'pos_block_interval': 60, 'pos_enabled': True,
                    'mining_enabled': True, 'pos_proposer_id': 'validator-1'}
        self.saved = {key: getattr(config.user, key, None) for key in defaults}
        for key, value in defaults.items():
            setattr(config.user, key, value)
        self.addCleanup(self._restore_config)

        miner = Miner.__new__(Miner)
        miner.lock = threading.RLock()
        miner._chain_manager = Mock()
        miner._chain_manager.last_block = self.parent
        miner._pre_block_logic = lambda block: None
        miner._mining_address = None
        miner._pos_scheduled = False
        miner._pos_round = None
        miner._pos_timer = None
        miner._pos_submit_at = None
        miner._pos_retry_timer = None
        miner._pos_cert_parent = None
        miner._pos_cert_ready_at = None
        miner._mining_block = None
        miner._certificate_provider = Mock()
        miner._pos_key = {'public_key': b'pk'}
        miner._select_pos_proposer = Mock(return_value=SimpleNamespace(
            key_id='validator-1', address=b'\x01' * 32))
        miner._pos_mode = Mock(return_value=True)
        miner._current_round = Mock(return_value=0)
        miner._certificate_status = Mock(return_value=(False, False))
        miner._attesters_expected = Mock(return_value=False)
        miner.create_block = Mock()
        self.miner = miner
        self.timers = []

    def _restore_config(self):
        for key, value in self.saved.items():
            setattr(config.user, key, value)

    def _later(self, delay, callback, *args):
        handle = Mock()
        self.timers.append((delay, callback, handle))
        return handle

    def _fake_block(self):
        block = Mock()
        block.block_number = 11
        block.prev_headerhash = self.parent.headerhash
        block.headerhash = b'n' * 32
        block.pbdata.header = SimpleNamespace(proposer_public_key=b'',
                                              proposer_signature=b'')
        return block

    def _prepare(self):
        return self.miner.prepare_next_unmined_block_template(
            mining_address=b'\x02' * 32, tx_pool=Mock(), parent_block=self.parent,
            parent_difficulty=0, dev_config=Mock())

    def test_round_zero_proposer_retries_until_certificate_is_ready(self):
        with patch('qsc.core.Miner.reactor') as m_reactor, \
                patch('qsc.core.Miner.ntp.getTime', return_value=1000):
            m_reactor.callLater.side_effect = self._later
            self.assertFalse(self._prepare())
            self.miner.create_block.assert_not_called()
            self.assertEqual(1, len(self.timers))
            self.assertEqual(self.miner.CERTIFICATE_RETRY_SECONDS,
                             self.timers[0][0])

            self.miner._certificate_status.return_value = (True, False)
            self.miner.create_block.return_value = self._fake_block()
            with patch('qsc.core.Miner.chainid.signing_chain_id',
                       return_value=b'cid'), \
                    patch('qsc.core.Miner.pos.sign_header', return_value=b'sig'):
                self.timers[0][1]()

        self.miner.create_block.assert_called_once()
        self.assertTrue(self.miner._pos_scheduled)
        self.assertEqual(0, self.miner._pos_round)
        self.assertIsNone(self.miner._pos_retry_timer)

    def test_attester_grace_waits_async_and_then_builds(self):
        self.miner._certificate_status.return_value = (True, False)
        self.miner._attesters_expected.return_value = True
        self.miner.create_block.return_value = self._fake_block()
        with patch('qsc.core.Miner.reactor') as m_reactor, \
                patch('qsc.core.Miner.ntp.getTime', return_value=1000), \
                patch('qsc.core.Miner.time.monotonic', return_value=100.0):
            m_reactor.callLater.side_effect = self._later
            self.assertFalse(self._prepare())
            self.miner.create_block.assert_not_called()
            self.assertEqual(1, len(self.timers))
            with patch('qsc.core.Miner.time.monotonic', return_value=102.0), \
                    patch('qsc.core.Miner.chainid.signing_chain_id',
                          return_value=b'cid'), \
                    patch('qsc.core.Miner.pos.sign_header', return_value=b'sig'):
                self.timers[0][1]()
        self.miner.create_block.assert_called_once()
        self.assertTrue(self.miner._pos_scheduled)

    def test_retry_stops_when_the_next_round_starts(self):
        with patch('qsc.core.Miner.reactor') as m_reactor, \
                patch('qsc.core.Miner.ntp.getTime', return_value=1000):
            m_reactor.callLater.side_effect = self._later
            self.assertFalse(self._prepare())
            self.miner._current_round.return_value = 1
            self.timers[0][1]()
        self.miner.create_block.assert_not_called()
        self.assertIsNone(self.miner._pos_retry_timer)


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
