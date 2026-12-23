# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import contextlib
import os
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core import config
from qsc.core.misc import logger
from qsc.generated import qsc_pb2
from qsc.services.PublicAPIService import PublicAPIService
from tests.blockchain.MockedBlockchain import MockedBlockchain
from tests.misc.helper import set_qsc_dir

logger.initialize_default()


@contextlib.contextmanager
def set_timeseries_size(new_size):
    old_value = config.dev.block_timeseries_size
    try:
        config.dev.block_timeseries_size = new_size
        yield
    finally:
        config.dev.block_timeseries_size = old_value


class TestPublicAPI(TestCase):
    def __init__(self, *args, **kwargs):
        super(TestPublicAPI, self).__init__(*args, **kwargs)


    def getStats_forking(self, timeseries_size):
        number_blocks = 10
        with MockedBlockchain.create(number_blocks) as mock_blockchain:
            with set_timeseries_size(timeseries_size):
                service = PublicAPIService(mock_blockchain.qsc_node)

                request = qsc_pb2.GetStatsReq(include_timeseries=True)
                stats = service.GetStats(request=request, context=None)
                self.assertEqual(timeseries_size, len(stats.block_timeseries))

                # Fork at node 9 with 2 blocks (b)
                block_9 = mock_blockchain.qsc_node.get_block_from_index(9)
                block_10 = mock_blockchain.qsc_node.get_block_last()
                block_10b = mock_blockchain.create_block(block_9.headerhash)
                mock_blockchain.add_block(block_10b)
                block_11b = mock_blockchain.create_block(block_10b.headerhash)
                mock_blockchain.add_block(block_11b)

                # Get time series
                request = qsc_pb2.GetStatsReq(include_timeseries=True)
                stats = service.GetStats(request=request, context=None)
                self.assertEqual(timeseries_size, len(stats.block_timeseries))

                # check stats have moved to the correct branch
                self.assertEqual(block_11b.headerhash, stats.block_timeseries[-1].header_hash)

                # Add back to the original chain (a)
                block_11 = mock_blockchain.create_block(block_10.headerhash)
                mock_blockchain.add_block(block_11)
                block_12 = mock_blockchain.create_block(block_11.headerhash)
                mock_blockchain.add_block(block_12)

                # Get time series
                request = qsc_pb2.GetStatsReq(include_timeseries=True)
                stats = service.GetStats(request=request, context=None)
                self.assertEqual(timeseries_size, len(stats.block_timeseries))
                # check stats have moved back to the correct branch
                self.assertEqual(block_12.headerhash, stats.block_timeseries[-1].header_hash)


class TestChainStats(TestCase):
    def test_state_size_survives_a_table_removed_during_the_walk(self):
        """LevelDB compacts while GetChainStats walks the state directory."""
        with set_qsc_dir('no_data'):
            state_dir = os.path.join(config.user.data_dir, 'state')
            os.makedirs(state_dir, exist_ok=True)
            for name, size in (('000001.ldb', 5), ('000002.ldb', 10)):
                with open(os.path.join(state_dir, name), 'wb') as handle:
                    handle.write(b'x' * size)

            real_getsize = os.path.getsize

            def flaky_getsize(path):
                if os.path.basename(path) == '000001.ldb':
                    raise FileNotFoundError(path)
                return real_getsize(path)

            service = PublicAPIService(Mock())
            with patch('qsc.services.PublicAPIService.os.path.getsize',
                       side_effect=flaky_getsize):
                stats = service.GetChainStats(request=qsc_pb2.GetChainStatsReq(),
                                              context=None)

        self.assertEqual(10, stats.state_size)



