# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase
from unittest.mock import Mock

from qsc.core import config, pos
from qsc.core.qrlnode import QRLNode
from qsc.generated import qsc_pb2
from qsc.services.PublicAPIService import PublicAPIService


class TestStakingInfoAPI(TestCase):
    def test_returns_parameters_and_account_stake(self):
        account = Mock()
        account.staked_balance = 123
        account.unbonding_balance = 45
        account.unbonding_height = 999
        account.pending_reward = 678
        chain_manager = Mock()
        chain_manager.height = 10
        chain_manager.finalized_height.return_value = 8
        chain_manager.get_optimized_address_state.return_value = account
        # An ordinary account is not in the registry, so no liveness walk is done.
        chain_manager.get_validator_registry.return_value = qsc_pb2.ValidatorRegistry()
        node = QRLNode(mining_address=b'')
        node.set_chain_manager(chain_manager)
        service = PublicAPIService(node)

        response = service.GetStakingInfo(
            qsc_pb2.GetStakingInfoReq(address=b'\x11' * 64), None)

        self.assertEqual(123, response.staked_balance)
        self.assertEqual(45, response.unbonding_balance)
        self.assertEqual(999, response.unbonding_height)
        self.assertEqual(678, response.pending_reward)
        self.assertEqual(int(config.dev.finality_min_stake), response.min_stake)
        self.assertEqual(int(config.user.stake_unbonding_blocks), response.unbonding_blocks)
        self.assertEqual(8, response.finalized_height)
        self.assertTrue(response.activated)
        self.assertEqual(0, response.missed_proposals)
        self.assertEqual(pos.LIVENESS_WINDOW_BLOCKS, response.liveness_window_blocks)

    def test_without_address_returns_parameters_only(self):
        chain_manager = Mock()
        chain_manager.height = 0
        chain_manager.finalized_height.return_value = 0
        node = QRLNode(mining_address=b'')
        node.set_chain_manager(chain_manager)
        response = PublicAPIService(node).GetStakingInfo(
            qsc_pb2.GetStakingInfoReq(), None)
        self.assertEqual(0, response.staked_balance)
        self.assertEqual(0, response.pending_reward)
        self.assertEqual(int(config.dev.finality_min_stake), response.min_stake)
