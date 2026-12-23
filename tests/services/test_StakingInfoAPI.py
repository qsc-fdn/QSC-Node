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
    def _service(self, height):
        chain_manager = Mock()
        chain_manager.height = height
        chain_manager.finalized_height.return_value = 8
        chain_manager.get_validator_registry.return_value = qsc_pb2.ValidatorRegistry()
        chain_manager.get_policy.return_value = qsc_pb2.PolicyRecord()
        chain_manager.get_policy_at.return_value = qsc_pb2.PolicyRecord()
        node = QRLNode(mining_address=b'')
        node.set_chain_manager(chain_manager)
        return PublicAPIService(node)

    def test_returns_parameters_and_account_stake(self):
        service = self._service(10)
        account = Mock()
        account.staked_balance = 123
        account.unbonding_balance = 45
        account.unbonding_height = 999
        account.pending_reward = 678
        service.qrlnode._chain_manager.get_optimized_address_state.return_value = account

        response = service.GetStakingInfo(
            qsc_pb2.GetStakingInfoReq(address=b'\x11' * 64), None)

        self.assertEqual(123, response.staked_balance)
        self.assertEqual(45, response.unbonding_balance)
        self.assertEqual(999, response.unbonding_height)
        self.assertEqual(678, response.pending_reward)
        self.assertEqual(pos.min_stake_at(11), response.min_stake)
        self.assertEqual(int(config.user.stake_unbonding_blocks), response.unbonding_blocks)
        self.assertEqual(8, response.finalized_height)
        self.assertTrue(response.activated)
        self.assertEqual(0, response.missed_proposals)
        self.assertEqual(pos.LIVENESS_WINDOW_BLOCKS, response.liveness_window_blocks)

    def test_without_address_returns_parameters_only(self):
        service = self._service(0)
        response = service.GetStakingInfo(
            qsc_pb2.GetStakingInfoReq(), None)
        self.assertEqual(0, response.staked_balance)
        self.assertEqual(0, response.pending_reward)
        self.assertEqual(pos.MIN_STAKE, response.min_stake)

    def test_min_stake_switches_at_the_activation_boundary(self):
        before = self._service(pos.MIN_STAKE_100K_ACTIVATION_HEIGHT - 2)
        at = self._service(pos.MIN_STAKE_100K_ACTIVATION_HEIGHT - 1)
        self.assertEqual(pos.MIN_STAKE,
                         before.GetStakingInfo(qsc_pb2.GetStakingInfoReq(), None).min_stake)
        self.assertEqual(pos.MIN_STAKE_100K,
                         at.GetStakingInfo(qsc_pb2.GetStakingInfoReq(), None).min_stake)

    def test_policy_error_returns_a_policy_response(self):
        service = self._service(10)
        service.qrlnode.get_policy_at = Mock(side_effect=ValueError('bad height'))
        context = Mock()
        response = service.GetPolicy(qsc_pb2.GetPolicyReq(height=1), context)
        self.assertIsInstance(response, qsc_pb2.GetPolicyResp)
        context.set_details.assert_called_once_with('bad height')

    def test_policy_rule_uses_the_response_height_floor(self):
        before = self._service(pos.MIN_STAKE_100K_ACTIVATION_HEIGHT - 1)
        response = before.GetPolicy(qsc_pb2.GetPolicyReq(), None)
        self.assertEqual(pos.MIN_STAKE_100K_ACTIVATION_HEIGHT - 1, response.height)
        self.assertEqual(pos.MIN_STAKE, response.rule_in_force.min_stake)

        at = self._service(pos.MIN_STAKE_100K_ACTIVATION_HEIGHT)
        response = at.GetPolicy(qsc_pb2.GetPolicyReq(), None)
        self.assertEqual(pos.MIN_STAKE_100K_ACTIVATION_HEIGHT, response.height)
        self.assertEqual(pos.MIN_STAKE_100K, response.rule_in_force.min_stake)

        later = self._service(pos.MIN_STAKE_100K_ACTIVATION_HEIGHT + 10)
        response = later.GetPolicy(
            qsc_pb2.GetPolicyReq(height=pos.MIN_STAKE_100K_ACTIVATION_HEIGHT), None)
        self.assertEqual(pos.MIN_STAKE_100K_ACTIVATION_HEIGHT, response.height)
        self.assertEqual(pos.MIN_STAKE_100K, response.rule_in_force.min_stake)
