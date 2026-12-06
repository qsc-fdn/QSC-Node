# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.core.misc import logger
from qsc.core.State import State
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.AddressState import AddressState
from qsc.core.MultiSigAddressState import MultiSigAddressState
from tests.misc.helper import get_alice_xmss, get_slave_xmss, set_qrl_dir, MAINNET_UNKNOWN_HASH_FN_ADDRESS

logger.initialize_default()

alice = get_alice_xmss()
slave = get_slave_xmss()


class TestOptimizedAddressState(TestCase):
    def setUp(self):
        with set_qrl_dir('no_data'):
            self.state = State()

    # TODO: Move this test to Optimized Address State
    def test_get_optimized_address_state(self):
        alice_xmss = get_alice_xmss()

        alice_address = alice_xmss.address
        address_state = OptimizedAddressState.get_optimized_address_state(self.state, alice_address)
        self.assertTrue(isinstance(address_state.address, bytes))

        alice_address = bytearray(alice_xmss.address)
        with self.assertRaises(TypeError):
            OptimizedAddressState.get_optimized_address_state(self.state, alice_address)

        alice_address = alice_xmss.address
        address_state = OptimizedAddressState.get_optimized_address_state(self.state, alice_address)
        addresses_state = {
            alice_address: address_state
        }
        self.assertTrue(isinstance(address_state.address, bytes))
        AddressState.put_addresses_state(self.state, addresses_state)

        address_state = OptimizedAddressState.get_optimized_address_state(self.state, alice_address)
        self.assertTrue(isinstance(address_state.address, bytes))

    def test_legacy_descriptor_address_is_refused(self):
        # theQRL/QRL#1816 kept a 0x0c-descriptor holder valid on the QRL chain.
        # No scheme here can produce its signature, so a payment to it would be
        # unspendable and consensus refuses the address instead.
        self.assertFalse(OptimizedAddressState.address_is_valid(MAINNET_UNKNOWN_HASH_FN_ADDRESS))
        self.assertFalse(MultiSigAddressState.address_is_valid(MAINNET_UNKNOWN_HASH_FN_ADDRESS))

        corrupted = bytearray(MAINNET_UNKNOWN_HASH_FN_ADDRESS)
        corrupted[-1] ^= 0xFF
        self.assertFalse(OptimizedAddressState.address_is_valid(bytes(corrupted)))

    def test_get_optimized_address_state2(self):
        alice_xmss = get_alice_xmss()

        alice_address = alice_xmss.address
        address_state = OptimizedAddressState.get_optimized_address_state(self.state, alice_address)
        addresses_state = {
            alice_address: address_state
        }
        self.assertTrue(isinstance(address_state.address, bytes))
        OptimizedAddressState.put_optimized_addresses_state(self.state, addresses_state)
        address_state = OptimizedAddressState.get_optimized_address_state(self.state, alice_address)
        self.assertTrue(isinstance(address_state.address, bytes))




