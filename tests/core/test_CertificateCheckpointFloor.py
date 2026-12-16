# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Certificate verification and retention below a signed checkpoint.

A checkpoint pins the header hash at its height, so every block below it is
already fixed by a hash the network signed. Those blocks' quorum certificates
add no trust, and a node that has dropped them must still be able to serve and
accept that history: verification skips below the checkpoint, and pruning drops
exactly the certificates the checkpoint has made redundant.
"""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core import checkpoints as cp
from qsc.core import config, pos
from qsc.core.ChainManager import ChainManager

HASH_A = 'aa' * 32
HASH_B = 'bb' * 32


class _FakePb:
    """Just enough of a Block protobuf for ClearField to be observable."""

    def __init__(self, certificate=b'certificate'):
        self.pos_certificate = certificate

    def ClearField(self, name):
        setattr(self, name, b'')


class _FakeBlock:
    def __init__(self, number):
        self.block_number = number
        self.pbdata = _FakePb()


class TestCertificateFloor(TestCase):
    def tearDown(self):
        if hasattr(config.user, 'manifest_checkpoints'):
            delattr(config.user, 'manifest_checkpoints')

    def test_no_checkpoint_means_no_floor(self):
        self.assertIsNone(cp.certificate_verification_floor())
        config.user.manifest_checkpoints = []
        self.assertIsNone(cp.certificate_verification_floor())

    def test_the_floor_is_the_lowest_checkpoint(self):
        config.user.manifest_checkpoints = [{'height': 900, 'hash': HASH_A},
                                            {'height': 300, 'hash': HASH_B}]
        self.assertEqual(300, cp.certificate_verification_floor())

    def test_an_unreadable_manifest_falls_back_to_checking_everything(self):
        config.user.manifest_checkpoints = [{'height': 'soon', 'hash': HASH_A}]
        self.assertIsNone(cp.certificate_verification_floor())

    def test_a_floor_can_be_passed_in_directly(self):
        self.assertEqual(42, cp.certificate_verification_floor({42: b'\x00' * 32}))


class TestVerificationBelowTheFloor(TestCase):
    def tearDown(self):
        if hasattr(config.user, 'manifest_checkpoints'):
            delattr(config.user, 'manifest_checkpoints')

    @staticmethod
    def _manager():
        manager = ChainManager.__new__(ChainManager)
        manager._checkpoints_raw = object()   # force a reparse from config
        manager._checkpoints_cache = {}
        return manager

    @staticmethod
    def _parent(number):
        return SimpleNamespace(block_number=number, headerhash=b'\x11' * 32,
                               prev_headerhash=b'\x22' * 32)

    def test_a_pruned_certificate_is_accepted_below_the_floor(self):
        config.user.manifest_checkpoints = [{'height': 5000, 'hash': HASH_B}]
        manager = self._manager()
        # No certificate at all, which is exactly what pruning leaves behind.
        self.assertTrue(manager.validate_pos_certificate(self._parent(4999), b'',
                                                         child_height=5000))
        self.assertTrue(manager.validate_pos_certificate(self._parent(4000), b'',
                                                         child_height=4001))

    def test_a_missing_certificate_is_still_rejected_above_the_floor(self):
        config.user.manifest_checkpoints = [{'height': 5000, 'hash': HASH_B}]
        manager = self._manager()
        # The checkpoint block is pinned by the checkpoint hash. Blocks above
        # it must still prove their parent final.
        self.assertTrue(manager.validate_pos_certificate(self._parent(5000), b'',
                                                         child_height=5001))
        self.assertFalse(manager.validate_pos_certificate(self._parent(5001), b'',
                                                          child_height=5002))

    def test_without_a_checkpoint_every_certificate_is_required(self):
        manager = self._manager()
        self.assertFalse(manager.validate_pos_certificate(self._parent(4999), b'',
                                                          child_height=5000))

    def test_before_certificate_activation_nothing_is_required(self):
        manager = self._manager()
        height = pos.CERTIFICATE_ACTIVATION_HEIGHT
        self.assertTrue(manager.validate_pos_certificate(self._parent(height - 2), b'',
                                                         child_height=height - 1))


class TestPruningFollowsTheFloor(TestCase):
    def tearDown(self):
        if hasattr(config.user, 'manifest_checkpoints'):
            delattr(config.user, 'manifest_checkpoints')

    def _manager(self, tip=10000):
        manager = ChainManager.__new__(ChainManager)
        manager._checkpoints_raw = object()
        manager._checkpoints_cache = {}
        manager.lock = __import__('threading').RLock()
        manager._last_block = SimpleNamespace(block_number=tip)
        manager._finality_height = 0
        manager._certificates_pruned_to = 0
        manager._state = Mock()
        manager._state.batch = object()
        self.cleared = []
        self.looked_up = []

        def _get_block(number):
            self.looked_up.append(number)
            return _FakeBlock(number)

        manager.get_block_by_number = _get_block
        return manager

    def _clear_field_patch(self):
        return patch('qsc.core.ChainManager.Block.put_block')

    def test_nothing_is_pruned_without_a_window_or_a_checkpoint(self):
        manager = self._manager()
        with self._clear_field_patch():
            self.assertEqual(0, manager.prune_block_certificates())
        self.assertEqual([], self.looked_up)

    def test_a_checkpoint_prunes_exactly_the_blocks_below_it(self):
        config.user.manifest_checkpoints = [{'height': 5000, 'hash': HASH_B}]
        manager = self._manager()
        with self._clear_field_patch() as put_block:
            pruned = manager.prune_block_certificates()
            cleared = sorted(call.args[1].block_number for call in put_block.call_args_list)
        self.assertGreater(pruned, 0)
        self.assertEqual(cleared, list(range(pos.CERTIFICATE_DIGEST_ACTIVATION_HEIGHT, 5000)))
        self.assertEqual(4999, max(cleared))
        # The checkpoint block itself keeps its certificate.
        self.assertNotIn(5000, cleared)

    def test_the_scan_does_not_walk_history_again(self):
        config.user.manifest_checkpoints = [{'height': 5000, 'hash': HASH_B}]
        manager = self._manager()
        with self._clear_field_patch():
            manager.prune_block_certificates()
        first = len(self.looked_up)
        self.assertGreater(first, 0)
        self.looked_up.clear()
        with self._clear_field_patch():
            self.assertEqual(0, manager.prune_block_certificates())
        self.assertEqual([], self.looked_up)

    def test_an_explicit_window_narrows_the_cutoff(self):
        config.user.manifest_checkpoints = [{'height': 5000, 'hash': HASH_B}]
        manager = self._manager()
        with self._clear_field_patch() as put_block:
            manager.prune_block_certificates(keep_blocks=config.dev.reorg_limit)
            cleared = [call.args[1].block_number for call in put_block.call_args_list]
        self.assertEqual(10000 - config.dev.reorg_limit, max(cleared))

    def test_a_window_below_the_reorg_limit_is_refused(self):
        manager = self._manager()
        with self.assertRaises(ValueError):
            manager.prune_block_certificates(keep_blocks=config.dev.reorg_limit - 1)


class TestFastSyncDefault(TestCase):
    def test_a_behind_node_bootstraps_from_a_checkpoint_by_default(self):
        # Off by default used to mean a fresh node replayed from genesis, which
        # cannot work once the certificates below a shipped checkpoint are gone.
        self.assertTrue(config.user.fast_sync_enabled)
        self.assertGreater(config.user.fast_sync_threshold_blocks, 0)
