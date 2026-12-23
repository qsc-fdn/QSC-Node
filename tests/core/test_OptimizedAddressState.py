# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.core.misc import logger
from qsc.core.State import State
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.AddressState import AddressState
from qsc.core.MultiSigAddressState import MultiSigAddressState
from tests.misc.helper import get_alice_key, get_slave_key, set_qsc_dir, MAINNET_UNKNOWN_HASH_FN_ADDRESS

logger.initialize_default()

alice = get_alice_key()
slave = get_slave_key()


class TestOptimizedAddressState(TestCase):
    def setUp(self):
        self._qsc_dir_ctx = set_qsc_dir('no_data')
        self._qsc_dir_ctx.__enter__()
        self.state = State()

    def tearDown(self):
        self.state._db.close()
        self._qsc_dir_ctx.__exit__(None, None, None)

    # TODO: Move this test to Optimized Address State
    def test_get_optimized_address_state(self):
        alice_key = get_alice_key()

        alice_address = alice_key.address
        address_state = OptimizedAddressState.get_optimized_address_state(self.state, alice_address)
        self.assertTrue(isinstance(address_state.address, bytes))

        alice_address = bytearray(alice_key.address)
        with self.assertRaises(TypeError):
            OptimizedAddressState.get_optimized_address_state(self.state, alice_address)

        alice_address = alice_key.address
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
        alice_key = get_alice_key()

        alice_address = alice_key.address
        address_state = OptimizedAddressState.get_optimized_address_state(self.state, alice_address)
        addresses_state = {
            alice_address: address_state
        }
        self.assertTrue(isinstance(address_state.address, bytes))
        OptimizedAddressState.put_optimized_addresses_state(self.state, addresses_state)
        address_state = OptimizedAddressState.get_optimized_address_state(self.state, alice_address)
        self.assertTrue(isinstance(address_state.address, bytes))




