# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.core import config
from qsc.core.fast_sync import checkpoint_for_height, fast_sync_server


class TestFastSync(TestCase):
    def _set_checkpoints(self, entries):
        config.user.manifest_checkpoints = entries

    def tearDown(self):
        if hasattr(config.user, 'manifest_checkpoints'):
            delattr(config.user, 'manifest_checkpoints')

    def _record(self, height, with_metadata=True):
        entry = {'height': height, 'hash': '11' * 32, 'total_coin_supply': 0}
        if with_metadata:
            entry['block_difficulty'] = '22' * 32
            entry['cumulative_difficulty'] = '33' * 32
        return entry



    def test_checkpoint_for_height_none(self):
        self._set_checkpoints([])
        self.assertIsNone(checkpoint_for_height(2000))

    def test_checkpoint_for_height_pos_requires_no_metadata(self):
        previous = config.user.pos_enabled
        config.user.pos_enabled = True
        self.addCleanup(setattr, config.user, 'pos_enabled', previous)
        self._set_checkpoints([self._record(100, with_metadata=False)])
        result = checkpoint_for_height(2000)
        self.assertIsNotNone(result)
        self.assertEqual(100, result[0])

    def test_checkpoint_without_supply_is_not_used_for_fast_sync(self):
        self._set_checkpoints([{'height': 100, 'hash': '11' * 32}])
        self.assertIsNone(checkpoint_for_height(2000))

    def test_fast_sync_server(self):
        previous = config.user.fast_sync_peer_api_port
        try:
            config.user.fast_sync_peer_api_port = 19009
            self.assertEqual('127.0.0.1:19009', fast_sync_server('127.0.0.1'))
        finally:
            config.user.fast_sync_peer_api_port = previous

    def test_default_prior_count_spans_an_epoch(self):
        from qsc.core import pos
        from qsc.core.fast_sync import default_prior_count
        self.assertEqual(int(pos.EPOCH_LENGTH) + int(pos.EPOCH_SEED_DELAY) + 16,
                         default_prior_count())

    def test_rpc_retry_retries_unavailable(self):
        import grpc
        from unittest.mock import patch
        from qsc.core.fast_sync import _rpc_with_retry

        class RetryableError(grpc.RpcError):
            def code(self):
                return grpc.StatusCode.UNAVAILABLE

        calls = []

        def call():
            calls.append(1)
            if len(calls) < 3:
                raise RetryableError()
            return 'ok'

        with patch('qsc.core.fast_sync.time.sleep') as sleep:
            self.assertEqual('ok', _rpc_with_retry(call, attempts=3, base_delay=1))
        self.assertEqual(3, len(calls))
        self.assertEqual(2, sleep.call_count)

    def test_rpc_retry_does_not_retry_other_errors(self):
        import grpc
        from qsc.core.fast_sync import _rpc_with_retry

        class FatalError(grpc.RpcError):
            def code(self):
                return grpc.StatusCode.INVALID_ARGUMENT

        calls = []

        def call():
            calls.append(1)
            raise FatalError()

        with self.assertRaises(FatalError):
            _rpc_with_retry(call, attempts=3)
        self.assertEqual(1, len(calls))

    def test_validate_prior_chain_accepts_linked_blocks(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from qsc.core.fast_sync import validate_prior_chain

        checkpoint = SimpleNamespace(block_number=10, prev_headerhash=b'\x02' * 32)
        block_nine = SimpleNamespace(block_number=9, prev_headerhash=b'\x03' * 32)
        block_eight = SimpleNamespace(block_number=8, prev_headerhash=b'\x04' * 32)
        checked = []

        def check_header(block, expected_hash, expected_height):
            checked.append((block.block_number, expected_hash, expected_height))

        with patch('qsc.core.fast_sync.validate_block_header', side_effect=check_header), \
                patch('qsc.core.fast_sync.validate_block_body'):
            validate_prior_chain(checkpoint, [block_eight, block_nine])
        self.assertEqual([(9, b'\x02' * 32, 9), (8, b'\x03' * 32, 8)], checked)

    def test_validate_prior_chain_rejects_gap(self):
        from types import SimpleNamespace
        from qsc.core.fast_sync import validate_prior_chain

        checkpoint = SimpleNamespace(block_number=10, prev_headerhash=b'\x02' * 32)
        gap = SimpleNamespace(block_number=8, prev_headerhash=b'\x03' * 32)
        with self.assertRaises(ValueError):
            validate_prior_chain(checkpoint, [gap])
        self.assertIsNone(validate_prior_chain(checkpoint, []))
