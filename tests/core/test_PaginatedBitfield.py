# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase
from unittest.mock import PropertyMock, patch
from math import ceil

from qsc.core import config
from qsc.core.misc import logger
from qsc.core.State import State
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.PaginatedBitfield import PaginatedBitfield
from tests.misc.helper import get_alice_xmss, get_slave_xmss, set_qrl_dir

logger.initialize_default()

alice = get_alice_xmss()
slave = get_slave_xmss()


class TestPaginatedBitfield(TestCase):
    def setUp(self):
        pass

    def test_generate_bitfield_key(self):
        with set_qrl_dir('no_data'):
            state = State()
            paginated_bitfield = PaginatedBitfield(True, state._db)
            address = b'addr1'
            page = 1
            expected_key = b'bitfield_' + address + b'_' + page.to_bytes(8, byteorder='big', signed=False)
            found_key = paginated_bitfield.generate_bitfield_key(address, page)
            self.assertEqual(expected_key, found_key)

    def test_load_bitfield_and_ots_key_reuse(self):
        with set_qrl_dir('no_data'):
            state = State()
            alice_xmss = get_alice_xmss(4)
            paginated_bitfield = PaginatedBitfield(True, state._db)
            self.assertFalse(paginated_bitfield.load_bitfield_and_ots_key_reuse(alice_xmss.address,
                                                                                0))
            addresses_state = {
                alice_xmss.address: OptimizedAddressState.get_default(alice_xmss.address)
            }
            paginated_bitfield.set_ots_key(addresses_state, alice_xmss.address, 0)
            self.assertTrue(paginated_bitfield.load_bitfield_and_ots_key_reuse(alice_xmss.address,
                                                                               0))

    @patch('qsc.core.config.DevConfig.ots_tracking_per_page', new_callable=PropertyMock, return_value=1024)
    @patch('qsc.core.config.DevConfig.ots_bitfield_size', new_callable=PropertyMock)
    def test_load_bitfield_and_ots_key_reuse_after_first_page(self,
                                                              mock_ots_bitfield_size,
                                                              mock_ots_tracking_per_page):
        with set_qrl_dir('no_data'):
            state = State()
            mock_ots_bitfield_size.return_value = ceil(config.dev.ots_tracking_per_page / 8)

            alice_xmss = get_alice_xmss(12)
            address = alice_xmss.address
            paginated_bitfield = PaginatedBitfield(True, state._db)
            ots_key_index = config.dev.ots_tracking_per_page + 1

            self.assertFalse(paginated_bitfield.load_bitfield_and_ots_key_reuse(address,
                                                                                ots_key_index))

            addresses_state = {
                address: OptimizedAddressState.get_default(address)
            }
            paginated_bitfield.set_ots_key(addresses_state, address, ots_key_index)
            self.assertTrue(paginated_bitfield.load_bitfield_and_ots_key_reuse(address,
                                                                               ots_key_index))

    @patch('qsc.core.config.DevConfig.ots_tracking_per_page', new_callable=PropertyMock, return_value=1024)
    @patch('qsc.core.config.DevConfig.ots_bitfield_size', new_callable=PropertyMock)
    def test_ots_key_reuse(self, mock_ots_bitfield_size, mock_ots_tracking_per_page):
        """
        Randomly using OTS key
        :return:
        """
        with set_qrl_dir('no_data'):
            state = State()

            mock_ots_bitfield_size.return_value = ceil(config.dev.ots_tracking_per_page / 8)
            paginated_bitfield = PaginatedBitfield(True, state._db)

            alice_xmss = get_alice_xmss(12)
            address = alice_xmss.address
            address_state = OptimizedAddressState.get_default(address)
            addresses_state = {address: address_state}
            bitfield_data = paginated_bitfield.get_paginated_data(address, 1)
            self.assertFalse(paginated_bitfield.ots_key_reuse(bitfield_data, 0))

            paginated_bitfield.set_ots_key(addresses_state, address, 0)
            bitfield_data = paginated_bitfield.get_paginated_data(address, 1)
            # False, as bitfield has been set but has not been written to state.
            self.assertFalse(paginated_bitfield.ots_key_reuse(bitfield_data, 0))

            # Writing bitfield to the state.
            paginated_bitfield.put_addresses_bitfield(None)
            bitfield_data = paginated_bitfield.get_paginated_data(address, 1)
            self.assertTrue(paginated_bitfield.ots_key_reuse(bitfield_data, 0))





